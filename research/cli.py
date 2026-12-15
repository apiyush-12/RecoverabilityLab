"""Research runner command line.

    python -m research.cli validate-config --config research/configs/smoke.json
    python -m research.cli plan            --config research/configs/smoke.json
    python -m research.cli generate        --config research/configs/smoke.json
    python -m research.cli status          --run-id RR-0001
    python -m research.cli resume          --run-id RR-0001
    python -m research.cli export          --run-id RR-0001 --dataset-version v1
    python -m research.cli split           --dataset-version v1 --seed 42
    python -m research.cli validate        --dataset-version v1
    python -m research.cli cleanup         --run-id RR-0001

``validate-config`` and ``plan`` work entirely offline: they parse the
configuration, expand the scenario plan and print the storage estimate
without touching any infrastructure. That makes it possible to check a
configuration before Docker is available, which is how the two bundled
configurations in this repository were checked.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from rlab_shared.research_config import (
    ConfigError,
    estimate_storage_mb,
    parse_config,
    plan_scenarios,
)

from research.control_plane import ControlPlaneClient, ControlPlaneError
from research.logging_config import configure_logging
from research.runner import ResearchRunner
from research.safety import sanitize
from research.settings import get_settings

logger = logging.getLogger("research.cli")

CONFIG_DIR = Path(__file__).resolve().parent / "configs"


def load_config_document(path_or_name: str) -> dict[str, Any]:
    """Load a configuration by path, or by name from the bundled configs."""
    candidate = Path(path_or_name)
    if not candidate.exists():
        bundled = CONFIG_DIR / f"{path_or_name}.json"
        if bundled.exists():
            candidate = bundled
        else:
            raise SystemExit(
                f"configuration '{path_or_name}' not found. Bundled configurations: "
                f"{sorted(item.stem for item in CONFIG_DIR.glob('*.json'))}"
            )
    try:
        return json.loads(candidate.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise SystemExit(f"{candidate} is not valid JSON: {exc}") from exc


# ---------------------------------------------------------------------------
# Offline commands
# ---------------------------------------------------------------------------


def command_validate_config(args: argparse.Namespace) -> int:
    document = load_config_document(args.config)
    try:
        config = parse_config(document)
    except ConfigError as exc:
        print(f"Invalid configuration: {exc}")
        return 1
    plan = plan_scenarios(config)
    print(f"Configuration '{config.name}' is valid.")
    print(f"  seed:              {config.seed}")
    print(f"  scenarios:         {len(plan)}")
    print(f"  workload groups:   {config.workload_group_count}")
    print(f"  profiles:          {', '.join(config.workload_profiles)}")
    print(f"  cleanup policy:    {config.cleanup_policy}")
    print(
        f"  estimated storage: {estimate_storage_mb(plan)} MB "
        "(an estimate from the configured profile ranges, not a measurement)"
    )
    return 0


def command_plan(args: argparse.Namespace) -> int:
    document = load_config_document(args.config)
    try:
        config = parse_config(document)
    except ConfigError as exc:
        print(f"Invalid configuration: {exc}")
        return 1
    plan = plan_scenarios(config)
    if args.json:
        print(json.dumps([item.to_dict() for item in plan], indent=2))
        return 0

    print(f"Plan for '{config.name}' (seed {config.seed}), {len(plan)} scenario(s):")
    print()
    print(f"{'#':>4}  {'group':<22} {'profile':<8} {'type':<36} {'severity':<8}")
    for item in plan:
        print(
            f"{item.sequence:>4}  {item.workload_group_id:<22} "
            f"{item.workload_profile:<8} {item.scenario_type:<36} {item.fault_severity:<8}"
        )
    print()
    print("Scenario type distribution:")
    for name, count in sorted(Counter(item.scenario_type for item in plan).items()):
        print(f"  {name:<40} {count}")
    print()
    print(
        f"Estimated storage: {estimate_storage_mb(plan)} MB. This is an estimate "
        "derived from the configured profile ranges. Measured usage is recorded "
        "on the run once it has actually generated something."
    )
    return 0


# ---------------------------------------------------------------------------
# Commands that need the running stack
# ---------------------------------------------------------------------------


def command_generate(args: argparse.Namespace) -> int:
    document = load_config_document(args.config)
    try:
        config = parse_config(document)
    except ConfigError as exc:
        print(f"Invalid configuration: {exc}")
        return 1

    runner = ResearchRunner()
    try:
        runner.preflight()
    except Exception as exc:  # noqa: BLE001 - reported, not raised, to the operator
        print(f"Cannot start: {sanitize(str(exc))}")
        return 2

    created = runner.client.create_run(config.to_dict(), start=True)
    run_id = created["research_run_id"]
    print(f"Created research run {run_id} with {created['total_scenarios']} scenario(s).")
    print(
        "Every backup and every verification below is produced by the real Phase 2 "
        "and Phase 3 engines. Labels come from the verification evidence, not from "
        "the injected fault."
    )
    result = runner.execute(run_id, config)
    _print_result(result)
    return 0 if result["status"] in ("COMPLETED", "CANCELLED") else 1


def command_resume(args: argparse.Namespace) -> int:
    runner = ResearchRunner()
    try:
        runner.preflight()
        run = runner.client.resume_run(args.run_id)
    except ControlPlaneError as exc:
        print(f"Cannot resume: {sanitize(str(exc))}")
        return 2
    config = parse_config(run["configuration"])
    print(
        f"Resuming {args.run_id}: {run['total_scenarios'] - run['finished_scenarios']} "
        "scenario(s) left."
    )
    result = runner.execute(args.run_id, config)
    _print_result(result)
    return 0 if result["status"] in ("COMPLETED", "CANCELLED") else 1


def command_status(args: argparse.Namespace) -> int:
    client = ControlPlaneClient()
    try:
        if args.run_id:
            run = client.get_run(args.run_id)
            _print_run(run)
            if args.scenarios:
                _print_scenarios(client.list_scenarios(args.run_id))
        else:
            runs = client.list_runs()
            if not runs:
                print("No research runs exist yet.")
                return 0
            for run in runs:
                print(
                    f"{run['research_run_id']}  {run['status']:<11} "
                    f"{run['completed_scenarios']}/{run['total_scenarios']} completed, "
                    f"{run['error_count']} error(s)"
                )
    except ControlPlaneError as exc:
        print(f"Cannot reach the control plane: {sanitize(str(exc))}")
        return 2
    return 0


def command_export(args: argparse.Namespace) -> int:
    client = ControlPlaneClient()
    try:
        dataset = client.export_dataset(
            dataset_version=args.dataset_version,
            research_run_ids=[args.run_id] if args.run_id else None,
            split_seed=args.seed,
            holdout_scenario_types=args.holdout_scenario_type or [],
            holdout_workload_profiles=args.holdout_profile or [],
            overwrite=args.overwrite,
        )
    except ControlPlaneError as exc:
        print(f"Export failed: {sanitize(str(exc))}")
        return 1
    _print_dataset(dataset)
    return 0


def command_split(args: argparse.Namespace) -> int:
    """Re-split an existing dataset version under a new seed.

    Implemented as a re-export at the same version, because a split is part
    of the exported artifacts. Requires ``--overwrite`` so a published
    dataset is never silently replaced.
    """
    if not args.overwrite:
        print(
            "Re-splitting rewrites the dataset's split files. Pass --overwrite to "
            "confirm, or export a new version instead."
        )
        return 1
    client = ControlPlaneClient()
    try:
        dataset = client.export_dataset(
            dataset_version=args.dataset_version,
            research_run_ids=None,
            split_seed=args.seed,
            holdout_scenario_types=args.holdout_scenario_type or [],
            holdout_workload_profiles=args.holdout_profile or [],
            overwrite=True,
        )
    except ControlPlaneError as exc:
        print(f"Split failed: {sanitize(str(exc))}")
        return 1
    _print_dataset(dataset)
    return 0


def command_validate(args: argparse.Namespace) -> int:
    client = ControlPlaneClient()
    try:
        datasets = client.list_datasets()
    except ControlPlaneError as exc:
        print(f"Cannot reach the control plane: {sanitize(str(exc))}")
        return 2
    match = next(
        (item for item in datasets if item["dataset_version"] == args.dataset_version),
        None,
    )
    if match is None:
        print(f"No dataset version '{args.dataset_version}' has been exported.")
        return 1
    quality = client.dataset_quality(match["dataset_id"])
    report = quality.get("report", {})
    print(f"Dataset {match['dataset_version']}: status {quality['quality_status']}")
    print(f"  rows:     {match['row_count']} ({match['healthy_count']} healthy, "
          f"{match['failed_count']} failed)")
    print(f"  excluded: {match['excluded_row_count']}")
    print(f"  groups:   {match['group_count']}")
    leakage = report.get("leakage", {})
    print(f"  leakage check passed: {leakage.get('passed')}")
    warnings = report.get("warnings") or []
    if warnings:
        print(f"  {len(warnings)} quality warning(s):")
        for warning in warnings:
            print(f"    - {warning}")
    else:
        print("  no quality warnings recorded")
    return 0 if quality["quality_status"] != "UNUSABLE" else 1


def command_cleanup(args: argparse.Namespace) -> int:
    client = ControlPlaneClient()
    try:
        result = client.cleanup_fixtures(args.run_id)
    except ControlPlaneError as exc:
        print(f"Cleanup failed: {sanitize(str(exc))}")
        return 1
    print(
        f"Removed {result['objects_removed']} object(s) and "
        f"{result['backup_records_removed']} fixture backup record(s)."
    )
    print(result["note"])
    return 0


# ---------------------------------------------------------------------------
# Printing
# ---------------------------------------------------------------------------


def _print_result(result: dict[str, Any]) -> None:
    print()
    print(f"Run {result['research_run_id']} finished with status {result['status']}.")
    print(
        f"  completed {result['completed']}, failed {result['failed']}, "
        f"skipped {result['skipped']}"
    )
    print(f"  generated {result['bytes_generated'] / 1048576:.1f} MB (measured)")
    if result.get("error_message"):
        print(f"  note: {result['error_message']}")
    print()
    print("Export a dataset with:")
    print(
        f"  python -m research.cli export --run-id {result['research_run_id']} "
        "--dataset-version v1"
    )


def _print_run(run: dict[str, Any]) -> None:
    print(f"Research run {run['research_run_id']} ({run['config_name']})")
    print(f"  status:    {run['status']}")
    print(f"  seed:      {run['seed']}")
    print(
        f"  scenarios: {run['completed_scenarios']} completed, "
        f"{run['error_count']} failed, {run['excluded_scenarios']} excluded, "
        f"{run['total_scenarios']} planned"
    )
    if run.get("generated_bytes"):
        print(f"  generated: {run['generated_bytes'] / 1048576:.1f} MB (measured)")
    if run.get("error_message"):
        print(f"  note:      {run['error_message']}")


def _print_scenarios(scenarios: list[dict[str, Any]]) -> None:
    print()
    print(f"{'scenario':<20} {'type':<36} {'status':<11} {'expected':<9} {'actual':<9}")
    for scenario in scenarios:
        print(
            f"{scenario['scenario_id']:<20} {scenario['scenario_type']:<36} "
            f"{scenario['status']:<11} {scenario['expected_outcome']:<9} "
            f"{scenario.get('actual_outcome') or '-':<9}"
        )


def _print_dataset(dataset: dict[str, Any]) -> None:
    print(f"Exported dataset {dataset['dataset_version']} ({dataset['dataset_id']}).")
    print(f"  rows:      {dataset['row_count']}")
    print(f"  healthy:   {dataset['healthy_count']}")
    print(f"  failed:    {dataset['failed_count']}")
    print(f"  excluded:  {dataset['excluded_row_count']}")
    print(f"  groups:    {dataset['group_count']}")
    print(
        f"  splits:    train {dataset['train_count']}, validation "
        f"{dataset['validation_count']}, test {dataset['test_count']}, holdout "
        f"{dataset['holdout_count']}"
    )
    print(f"  quality:   {dataset['quality_status']}")
    print(f"  location:  {dataset['export_location']}")
    print(f"  checksum:  {dataset['checksum']}")
    print()
    print("Read dataset_card.md and dataset_report.json before using this dataset.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m research.cli",
        description="RecoverabilityLab research dataset generation",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    config_parser = sub.add_parser(
        "validate-config", help="validate a configuration without touching anything"
    )
    config_parser.add_argument("--config", required=True)
    config_parser.set_defaults(handler=command_validate_config)

    plan_parser = sub.add_parser("plan", help="print the reproducible scenario plan")
    plan_parser.add_argument("--config", required=True)
    plan_parser.add_argument("--json", action="store_true")
    plan_parser.set_defaults(handler=command_plan)

    generate = sub.add_parser("generate", help="create and execute a research run")
    generate.add_argument("--config", required=True)
    generate.set_defaults(handler=command_generate)

    status = sub.add_parser("status", help="show research run progress")
    status.add_argument("--run-id")
    status.add_argument("--scenarios", action="store_true")
    status.set_defaults(handler=command_status)

    resume = sub.add_parser("resume", help="continue an interrupted run")
    resume.add_argument("--run-id", required=True)
    resume.set_defaults(handler=command_resume)

    export = sub.add_parser("export", help="export a versioned dataset")
    export.add_argument("--dataset-version", required=True)
    export.add_argument("--run-id")
    export.add_argument("--seed", type=int, default=42)
    export.add_argument("--holdout-scenario-type", action="append")
    export.add_argument("--holdout-profile", action="append")
    export.add_argument("--overwrite", action="store_true")
    export.set_defaults(handler=command_export)

    split = sub.add_parser("split", help="re-split an exported dataset")
    split.add_argument("--dataset-version", required=True)
    split.add_argument("--seed", type=int, default=42)
    split.add_argument("--holdout-scenario-type", action="append")
    split.add_argument("--holdout-profile", action="append")
    split.add_argument("--overwrite", action="store_true")
    split.set_defaults(handler=command_split)

    validate = sub.add_parser("validate", help="print a dataset's quality report")
    validate.add_argument("--dataset-version", required=True)
    validate.set_defaults(handler=command_validate)

    cleanup = sub.add_parser("cleanup", help="remove a run's disposable fixtures")
    cleanup.add_argument("--run-id", required=True)
    cleanup.set_defaults(handler=command_cleanup)

    return parser


def main(argv: list[str] | None = None) -> int:
    configure_logging(get_settings().log_level)
    args = build_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    sys.exit(main())
