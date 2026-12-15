"""Research experiment configuration and report compilation.

Run inside the backend container:

    docker compose exec backend python -m app.experiments config
    docker compose exec backend python -m app.experiments report --report-id pilot-v1

``report`` compiles the six Phase 7 experiments from what has actually been
recorded: research scenarios and their executed verification outcomes,
registered research models and their stored metrics, saved scheduling
evaluation reports, and measured durations. It runs no backup, no
verification, no training and no evaluation. Every section without
eligible data is written as PENDING with the reason; no number is ever
filled in.

Output (on the research data volume):

    scheduling_evaluations/../experiment_reports/<report-id>/
        report.md   human-readable, with PENDING sections marked
        report.json the same content, machine-readable
        *.csv       one table per populated section
"""
from __future__ import annotations

import argparse
import csv
import json
import platform
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.session import SessionLocal
from app.models import (
    Backup,
    DatasetVersion,
    MLModel,
    MLPrediction,
    ResearchScenario,
    VerificationPlan,
    VerificationRun,
)
from app.models.enums import (
    MODEL_ORIGIN_RESEARCH,
    PREDICTION_AVAILABLE,
    RESEARCH_SCENARIO_COMPLETED,
    SCENARIO_TYPES,
)

CONFIG_DIR = Path(__file__).resolve().parent / "experiment_configs"
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PENDING = "PENDING"


class ExperimentError(RuntimeError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def load_config(name: str = "default") -> dict[str, Any]:
    """Configs are named, not pathed: only bundled files can be loaded."""
    if not NAME_PATTERN.match(name):
        raise ExperimentError(f"config name {name!r} must match {NAME_PATTERN.pattern}")
    path = CONFIG_DIR / f"{name}.json"
    if not path.is_file():
        raise ExperimentError(f"no experiment config named {name!r} in {CONFIG_DIR}")
    return json.loads(path.read_text(encoding="utf-8"))


def software_versions() -> dict[str, str]:
    versions = {"python": platform.python_version()}
    for module in ("sklearn", "numpy", "pandas", "scipy", "fastapi", "sqlalchemy"):
        try:
            versions[module] = __import__(module).__version__
        except Exception:  # noqa: BLE001 - absent library is reported, not fatal
            versions[module] = "not installed"
    return versions


def _loads(text: str | None, default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def _summary(values: list[float]) -> dict[str, Any]:
    clean = sorted(v for v in values if v is not None)
    if not clean:
        return {"count": 0, "median": None, "p90": None, "max": None}
    p90 = clean[min(len(clean) - 1, int(round(0.9 * (len(clean) - 1))))]
    return {
        "count": len(clean),
        "median": round(statistics.median(clean), 3),
        "p90": round(p90, 3),
        "max": round(clean[-1], 3),
    }


def _pending(reason: str) -> dict[str, Any]:
    return {"status": PENDING, "reason": reason}


# ---------------------------------------------------------------------------
# The six experiments
# ---------------------------------------------------------------------------


def experiment_1(session: Session) -> dict[str, Any]:
    """Recovery verification outcomes per controlled scenario type."""
    scenarios = list(session.execute(select(ResearchScenario)).scalars())
    completed = [s for s in scenarios if s.status == RESEARCH_SCENARIO_COMPLETED and s.actual_outcome]
    if not completed:
        return _pending("no research scenario has completed with an executed verification outcome")
    rows = []
    for scenario_type in SCENARIO_TYPES:
        group = [s for s in completed if s.scenario_type == scenario_type]
        outcomes: dict[str, int] = {}
        for s in group:
            outcomes[s.actual_outcome] = outcomes.get(s.actual_outcome, 0) + 1
        rows.append({
            "scenario_type": scenario_type,
            "completed": len(group),
            "passed": outcomes.get("PASSED", 0),
            "failed": outcomes.get("FAILED", 0),
            "error": outcomes.get("ERROR", 0),
            "other": sum(v for k, v in outcomes.items() if k not in ("PASSED", "FAILED", "ERROR")),
            "mismatched_expectation": sum(1 for s in group if s.outcome_matched_expectation is False),
        })
    categories: dict[str, int] = {}
    ids = [s.verification_id for s in completed if s.verification_id]
    for run in session.execute(select(VerificationRun).where(VerificationRun.verification_id.in_(ids))).scalars():
        key = run.failure_category or "NONE"
        categories[key] = categories.get(key, 0) + 1
    return {
        "status": "AVAILABLE",
        "scenario_count": len(scenarios),
        "completed_with_outcome": len(completed),
        "workload_groups": len({s.workload_group_id for s in completed}),
        "by_scenario_type": rows,
        "failure_categories": categories,
        "note": "Outcomes are executed verification verdicts. Expected outcomes are assertions; mismatches are counted, never used as labels.",
    }


def _research_models(session: Session, dataset_version: str | None) -> list[MLModel]:
    query = select(MLModel).where(MLModel.origin == MODEL_ORIGIN_RESEARCH)
    if dataset_version:
        query = query.where(MLModel.dataset_version == dataset_version)
    return list(session.execute(query.order_by(MLModel.created_at)).scalars())


def experiment_2(session: Session, config: dict[str, Any]) -> dict[str, Any]:
    """Model comparison from stored validation and test metrics."""
    models = _research_models(session, config["dataset"].get("dataset_version"))
    if not models:
        return _pending("no research-trained model is registered for the configured dataset")
    rows = []
    for model in models:
        for partition, payload in (("validation", model.validation_metrics), ("test", model.test_metrics)):
            metrics = _loads(payload, {}) or {}
            c, r, k = metrics.get("classification", {}), metrics.get("ranking", {}), metrics.get("calibration", {})
            rows.append({
                "model_id": model.model_id,
                "model_type": model.model_type,
                "dataset_version": model.dataset_version,
                "partition": partition,
                "samples": metrics.get("sample_count"),
                "positives": metrics.get("positive_count"),
                "precision": c.get("precision"),
                "recall": c.get("recall"),
                "f1": c.get("f1"),
                "balanced_accuracy": c.get("balanced_accuracy"),
                "roc_auc": r.get("roc_auc"),
                "average_precision": r.get("average_precision"),
                "brier_score": k.get("brier_score"),
                "log_loss": k.get("log_loss"),
                "confusion_matrix": json.dumps(metrics.get("confusion_matrix") or {}),
            })
    return {
        "status": "AVAILABLE",
        "models": rows,
        "selection_rationales": {m.model_id: m.selection_rationale for m in models},
        "note": "Validation selected and calibrated each model and is optimistic. Test was read once. "
        "Majority and rule baselines are scored inside each training run; see each model's "
        "evaluation.json artifact and selection rationale.",
    }


def experiment_3(session: Session, config: dict[str, Any]) -> dict[str, Any]:
    """Uncertainty behaviour, as recorded by training."""
    models = _research_models(session, config["dataset"].get("dataset_version"))
    profiles = {}
    for model in models:
        stored = _loads(model.uncertainty_metrics, {}) or {}
        if stored.get("profile"):
            profiles[model.model_id] = {
                "method": model.uncertainty_method,
                "profile": stored.get("profile"),
                "configuration": stored.get("configuration"),
            }
    if not profiles:
        return _pending("no research model has a recorded uncertainty error profile")
    return {
        "status": "AVAILABLE",
        "profiles": profiles,
        "questions_left_to_the_analyst": [
            "Does the error rate rise with uncertainty? If not, the uncertainty term should not be weighted.",
            "On held-out scenario types or workload profiles, is uncertainty higher and error higher?",
            "Does UNCERTAINTY_AWARE beat RISK_ONLY in Experiment 5 at equal budgets?",
        ],
        "note": "Uncertainty is disagreement between models fitted on resampled workload groups; it is not a confidence interval.",
    }


def experiment_4_5(config: dict[str, Any]) -> dict[str, Any]:
    """Scheduling comparisons and ablations, from saved evaluation reports."""
    root = Path(get_settings().research_data_dir) / "scheduling_evaluations"
    reports = []
    if root.is_dir():
        for directory in sorted(root.iterdir()):
            path = directory / "report.json"
            if path.is_file():
                document = _loads(path.read_text(encoding="utf-8"), {})
                reports.append({
                    "evaluation_id": document.get("evaluation_id", directory.name),
                    "dataset_version": document.get("dataset_version"),
                    "split": document.get("split"),
                    "model": document.get("model"),
                    "research_evidence": document.get("results_are_research_evidence", False),
                    "workload_groups": document.get("workload_groups"),
                    "confirmed_failures": document.get("confirmed_failures"),
                    "summary": document.get("summary", []),
                    "warnings": document.get("warnings", []),
                    "replay_differences": document.get("replay_differences_from_live_scheduling", []),
                })
    if not reports:
        return _pending("no scheduling evaluation report has been saved (app.scheduling.cli evaluate)")
    return {"status": "AVAILABLE", "reports": reports,
            "configured": config.get("scheduling", {})}


def experiment_6(session: Session) -> dict[str, Any]:
    """Measured durations, by workload profile where research scenarios exist."""
    profile_of = {
        s.backup_id: s.workload_profile
        for s in session.execute(select(ResearchScenario)).scalars()
        if s.backup_id
    }
    runs = [r for r in session.execute(select(VerificationRun)).scalars() if r.status in ("PASSED", "FAILED")]
    backups = [b for b in session.execute(select(Backup)).scalars() if b.status == "COMPLETED"]
    predictions = [
        p.inference_duration_ms
        for p in session.execute(select(MLPrediction)).scalars()
        if p.prediction_status == PREDICTION_AVAILABLE and p.inference_duration_ms is not None
    ]
    planning = [
        (_loads(plan.configuration_snapshot, {}).get("selection") or {}).get("planning_duration_ms")
        for plan in session.execute(select(VerificationPlan)).scalars()
    ]
    planning = [p for p in planning if isinstance(p, (int, float))]
    if not runs and not backups and not predictions and not planning:
        return _pending("no backup, verification, prediction or plan has been recorded")

    def by_profile(items, key, attribute):
        groups: dict[str, list[float]] = {}
        for item in items:
            value = getattr(item, attribute)
            if value is None:
                continue
            groups.setdefault(profile_of.get(key(item), "NON_RESEARCH"), []).append(float(value))
        return {profile: _summary(values) for profile, values in sorted(groups.items())}

    return {
        "status": "AVAILABLE",
        "backup_duration_seconds": by_profile(backups, lambda b: b.backup_id, "duration_seconds"),
        "database_restore_seconds": by_profile(runs, lambda r: r.backup_id, "database_restore_seconds"),
        "object_restore_seconds": by_profile(runs, lambda r: r.backup_id, "object_restore_seconds"),
        "validation_seconds": by_profile(runs, lambda r: r.backup_id, "validation_seconds"),
        "total_verification_seconds": by_profile(runs, lambda r: r.backup_id, "duration_seconds"),
        "ml_inference_ms": _summary(predictions),
        "scheduling_planning_ms": _summary(planning),
        "note": "Single-host controlled prototype. Not a statement about enterprise production scalability. "
        "Only conclusive (PASSED/FAILED) verifications are included in restore timings.",
    }


# ---------------------------------------------------------------------------
# Report writing
# ---------------------------------------------------------------------------


def compile_report(session: Session, config: dict[str, Any], report_id: str) -> dict[str, Any]:
    datasets = list(session.execute(select(DatasetVersion)).scalars())
    return {
        "report_id": report_id,
        "generated_at": _utcnow().isoformat(),
        "config": config,
        "software_versions": software_versions(),
        "datasets": [
            {"dataset_version": d.dataset_version, "rows": d.row_count, "groups": d.group_count,
             "healthy": d.healthy_count, "failed": d.failed_count, "quality": d.quality_status,
             "splits": {"train": d.train_count, "validation": d.validation_count,
                        "test": d.test_count, "holdout": d.holdout_count}}
            for d in datasets
        ],
        "experiments": {
            "1_recovery_verification": experiment_1(session),
            "2_model_comparison": experiment_2(session, config),
            "3_uncertainty": experiment_3(session, config),
            "4_5_scheduling_and_ablation": experiment_4_5(config),
            "6_performance": experiment_6(session),
        },
        "integrity_note": "Compiled from recorded outcomes only. Sections marked PENDING have no eligible data; "
        "no value was estimated or substituted. Small samples, class imbalance and few workload "
        "groups must be reported alongside any figure.",
    }


def _markdown(report: dict[str, Any]) -> str:
    lines = [f"# RecoverabilityLab experiment report `{report['report_id']}`", "",
             f"Generated {report['generated_at']}. {report['integrity_note']}", "",
             "## Datasets", ""]
    if report["datasets"]:
        lines += ["| Version | Rows | Groups | Healthy | Failed | Quality |", "|---|---|---|---|---|---|"]
        lines += [f"| {d['dataset_version']} | {d['rows']} | {d['groups']} | {d['healthy']} | {d['failed']} | {d['quality']} |"
                  for d in report["datasets"]]
    else:
        lines.append(f"**{PENDING}**: no dataset has been exported.")
    titles = {
        "1_recovery_verification": "Experiment 1: backup recovery verification",
        "2_model_comparison": "Experiment 2: model comparison",
        "3_uncertainty": "Experiment 3: uncertainty evaluation",
        "4_5_scheduling_and_ablation": "Experiments 4 and 5: scheduling comparison and ablation",
        "6_performance": "Experiment 6: performance (controlled prototype)",
    }
    for key, title in titles.items():
        section = report["experiments"][key]
        lines += ["", f"## {title}", ""]
        if section.get("status") == PENDING:
            lines.append(f"**{PENDING}**: {section['reason']}.")
            continue
        if key == "1_recovery_verification":
            lines += ["| Scenario | Completed | Passed | Failed | Error | Mismatched expectation |", "|---|---|---|---|---|---|"]
            lines += [f"| {r['scenario_type']} | {r['completed']} | {r['passed']} | {r['failed']} | {r['error']} | {r['mismatched_expectation']} |"
                      for r in section["by_scenario_type"]]
        elif key == "2_model_comparison":
            lines += ["| Model | Type | Partition | Precision | Recall | F1 | Bal. acc. | ROC-AUC | AP | Brier | Log loss |",
                      "|---|---|---|---|---|---|---|---|---|---|---|"]
            lines += [f"| {r['model_id']} | {r['model_type']} | {r['partition']} | {r['precision']} | {r['recall']} | {r['f1']} | "
                      f"{r['balanced_accuracy']} | {r['roc_auc']} | {r['average_precision']} | {r['brier_score']} | {r['log_loss']} |"
                      for r in section["models"]]
        elif key == "4_5_scheduling_and_ablation":
            for entry in section["reports"]:
                lines += [f"### `{entry['evaluation_id']}` ({entry['split']}, research evidence: {entry['research_evidence']})", "",
                          "| Strategy | Budget | Recall | Precision | Failures/hour | Dispatch recall |", "|---|---|---|---|---|---|"]
                lines += [f"| {r.get('strategy_label', r['strategy'])} | {r['budget_fraction']} | {r.get('recall')} | {r.get('precision')} | "
                          f"{r.get('failures_per_hour')} | {r.get('dispatch_recall')} |" for r in entry["summary"]]
        lines += ["", "```json", json.dumps({k: v for k, v in section.items() if k not in ("by_scenario_type", "models")},
                                            indent=2, default=str)[:6000], "```"]
        if section.get("note"):
            lines += ["", f"_{section['note']}_"]
    lines += ["", "## Results template", "",
              "Interpretation, threats to validity and conclusions are written by the authors after reading "
              "the sections above. See docs/RESEARCH_METHODOLOGY.md for the template. A negative or inconclusive "
              "result is reported as such."]
    return "\n".join(lines) + "\n"


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def write_report(report: dict[str, Any], report_id: str) -> Path:
    if not NAME_PATTERN.match(report_id):
        raise ExperimentError(f"report id {report_id!r} must match {NAME_PATTERN.pattern}")
    directory = Path(get_settings().research_data_dir) / "experiment_reports" / report_id
    if directory.exists() and any(directory.iterdir()):
        raise ExperimentError(f"report {report_id} already exists; choose a new id")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report.json").write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    (directory / "report.md").write_text(_markdown(report), encoding="utf-8")
    experiments = report["experiments"]
    if experiments["1_recovery_verification"].get("status") != PENDING:
        _write_csv(directory / "experiment1_scenarios.csv", experiments["1_recovery_verification"]["by_scenario_type"])
    if experiments["2_model_comparison"].get("status") != PENDING:
        _write_csv(directory / "experiment2_models.csv", experiments["2_model_comparison"]["models"])
    if experiments["4_5_scheduling_and_ablation"].get("status") != PENDING:
        rows = [{"evaluation_id": e["evaluation_id"], **r}
                for e in experiments["4_5_scheduling_and_ablation"]["reports"] for r in e["summary"]]
        _write_csv(directory / "experiment4_5_scheduling.csv", rows)
    return directory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.experiments")
    sub = parser.add_subparsers(dest="command", required=True)
    show = sub.add_parser("config", help="print the experiment configuration and software versions")
    show.add_argument("--name", default="default")
    report = sub.add_parser("report", help="compile recorded results into Markdown, JSON and CSV")
    report.add_argument("--name", default="default")
    report.add_argument("--report-id", required=True)
    args = parser.parse_args(argv)
    try:
        config = load_config(args.name)
        if args.command == "config":
            print(json.dumps({"config": config, "software_versions": software_versions()}, indent=2))
            return 0
        session = SessionLocal()
        try:
            document = compile_report(session, config, args.report_id)
        finally:
            session.close()
        directory = write_report(document, args.report_id)
    except ExperimentError as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    pending = [k for k, v in document["experiments"].items() if v.get("status") == PENDING]
    print(json.dumps({"written_to": str(directory), "pending_sections": pending}, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
