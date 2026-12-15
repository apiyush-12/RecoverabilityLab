"""Verification scheduling command line.

Run inside the backend container, which holds the control plane database,
the research dataset volume and the model volume:

    docker compose exec backend python -m app.scheduling.cli status
    docker compose exec backend python -m app.scheduling.cli policies
    docker compose exec backend python -m app.scheduling.cli candidates --policy-id VPOL-0001
    docker compose exec backend python -m app.scheduling.cli plan --policy-id VPOL-0001
    docker compose exec backend python -m app.scheduling.cli plan --strategy RULE_BASED --budget 1800
    docker compose exec backend python -m app.scheduling.cli plans
    docker compose exec backend python -m app.scheduling.cli explain --plan-id VP-0001
    docker compose exec backend python -m app.scheduling.cli approve --plan-id VP-0001
    docker compose exec backend python -m app.scheduling.cli execute --plan-id VP-0001
    docker compose exec backend python -m app.scheduling.cli report --plan-id VP-0001
    docker compose exec backend python -m app.scheduling.cli cancel --plan-id VP-0001
    docker compose exec backend python -m app.scheduling.cli evaluate \
        --dataset-version v1 --model-id ML-0001 --split test --evaluation-id eval-v1-test
    docker compose exec backend python -m app.scheduling.cli tune \
        --dataset-version v1 --model-id ML-0001
    docker compose exec backend python -m app.scheduling.cli evaluations

``execute`` only marks a plan RUNNING. Dispatch is owned by the backend's
verification-scheduler thread, the single execution owner, so a CLI
process can never dispatch the same item as the server.

Datasets and models are named by registered version and identifier only;
no command accepts a filesystem path.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.ml import registry
from app.ml.dataset import DatasetError, load_dataset
from app.models.enums import (
    SCHEDULING_STRATEGIES,
    SELECTION_METHODS,
    SPLIT_HOLDOUT,
    SPLIT_TEST,
    SPLIT_VALIDATION,
)
from app.scheduling import evaluation, execution, planning, service
from app.scheduling.policy import PolicyError, list_policies, policy_to_dict
from app.scheduling.scoring import Weights


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, default=str))


def _overrides(args: argparse.Namespace) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    if getattr(args, "strategy", None):
        overrides["scheduling_strategy"] = args.strategy
    if getattr(args, "budget", None) is not None:
        overrides["verification_budget_seconds"] = args.budget
    if getattr(args, "max_tests", None) is not None:
        overrides["maximum_tests_per_plan"] = args.max_tests
    if getattr(args, "application", None):
        overrides["application_scope"] = args.application
    if getattr(args, "selection_method", None):
        overrides["selection_method"] = args.selection_method
    return overrides


def cmd_status(session: Session, args: argparse.Namespace) -> int:
    _print(service.status(session))
    return 0


def cmd_policies(session: Session, args: argparse.Namespace) -> int:
    _print([policy_to_dict(p) for p in list_policies(session)])
    return 0


def cmd_candidates(session: Session, args: argparse.Namespace) -> int:
    policy = service.resolve_policy(session, args.policy_id, _overrides(args))
    _print(service.candidates(session, policy))
    return 0


def cmd_plan(session: Session, args: argparse.Namespace) -> int:
    policy = service.resolve_policy(session, args.policy_id, _overrides(args))
    plan = planning.generate_plan(session, policy)
    _print(service.plan_to_dict(plan))
    return 0


def cmd_plans(session: Session, args: argparse.Namespace) -> int:
    _print(service.list_plans(session, status=args.status, limit=args.limit))
    return 0


def cmd_explain(session: Session, args: argparse.Namespace) -> int:
    plan = execution.get_plan(session, args.plan_id)
    items = execution.plan_items(session, plan.plan_id)
    _print(
        {
            "plan": service.plan_to_dict(plan),
            "decisions": [service.item_to_dict(i)["explanation"] for i in items],
        }
    )
    return 0


def cmd_approve(session: Session, args: argparse.Namespace) -> int:
    _print(service.plan_to_dict(execution.approve_plan(session, args.plan_id)))
    return 0


def cmd_execute(session: Session, args: argparse.Namespace) -> int:
    plan = execution.start_execution(session, args.plan_id)
    payload = service.plan_to_dict(plan)
    payload["note"] = (
        "Marked RUNNING. The backend's verification scheduler dispatches one item at a "
        "time; follow progress with `report`."
    )
    _print(payload)
    return 0


def cmd_cancel(session: Session, args: argparse.Namespace) -> int:
    _print(service.plan_to_dict(execution.cancel_plan(session, args.plan_id, reason=args.reason)))
    return 0


def cmd_report(session: Session, args: argparse.Namespace) -> int:
    _print(service.report(session, execution.get_plan(session, args.plan_id)))
    return 0


def _load_for_evaluation(session: Session, args: argparse.Namespace):
    dataset = load_dataset(session, args.dataset_version, include_policy_features=True)
    record = registry.get_model(session, args.model_id)
    if record is None:
        raise evaluation.EvaluationError(f"model {args.model_id} was not found")
    model_info = {
        "model_id": record.model_id,
        "model_version": f"{record.model_name}-{record.model_version}",
        "origin": record.origin,
        "dataset_version": record.dataset_version,
        "feature_schema_version": record.feature_schema_version,
    }
    return dataset, record, model_info


def _weights(args: argparse.Namespace) -> Weights:
    return Weights(args.risk_weight, args.uncertainty_weight, args.dependency_weight,
                   args.urgency_weight)


def cmd_evaluate(session: Session, args: argparse.Namespace) -> int:
    try:
        dataset, record, model_info = _load_for_evaluation(session, args)
        config = evaluation.EvaluationConfig(
            split=args.split,
            budget_fractions=tuple(args.budgets),
            weights=_weights(args),
            seed=args.seed,
            random_repeats=args.random_repeats,
            resampling=args.resampling,
            bootstrap_replicates=args.replicates,
            maximum_tests=args.max_tests,
            feature_availability=args.feature_availability,
        ).validate()
        predictions = evaluation.score_with_model(dataset, record, dataset.split_ids(args.split))
        report = evaluation.evaluate(
            dataset, predictions, config, model_info=model_info,
            evaluation_id=args.evaluation_id,
        )
        directory = evaluation.write_report(report, args.evaluation_id)
    except (DatasetError, evaluation.EvaluationError, registry.RegistryError) as exc:
        _print({"evaluated": False, "error": str(exc)})
        return 2
    _print({"evaluated": True, "written_to": str(directory), "summary": report["summary"],
            "warnings": report["warnings"], "evidence_note": report["evidence_note"]})
    return 0


def cmd_tune(session: Session, args: argparse.Namespace) -> int:
    try:
        dataset, record, model_info = _load_for_evaluation(session, args)
        ids = dataset.split_ids(SPLIT_VALIDATION)
        predictions = evaluation.score_with_model(dataset, record, ids)
        observed = evaluation.read_observed_costs(dataset.directory)
        replay = evaluation.build_replay(
            dataset, predictions, observed, split=SPLIT_VALIDATION, maximum_deferral_hours=None
        )
        result = evaluation.tune_weights(replay, split=SPLIT_VALIDATION,
                                         budget_fractions=tuple(args.budgets))
    except (DatasetError, evaluation.EvaluationError, registry.RegistryError) as exc:
        _print({"tuned": False, "error": str(exc)})
        return 2
    result["model"] = model_info
    result["ranking"] = result["ranking"][: args.top]
    _print(result)
    return 0


def cmd_evaluations(session: Session, args: argparse.Namespace) -> int:
    _print(service.list_evaluations())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.scheduling.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status").set_defaults(func=cmd_status)
    sub.add_parser("policies").set_defaults(func=cmd_policies)

    def plan_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--policy-id")
        p.add_argument("--strategy", choices=SCHEDULING_STRATEGIES)
        p.add_argument("--budget", type=int, help="verification budget in seconds")
        p.add_argument("--max-tests", type=int)
        p.add_argument("--application", action="append", help="repeatable application id")
        p.add_argument("--selection-method", choices=SELECTION_METHODS)

    candidates = sub.add_parser("candidates")
    plan_options(candidates)
    candidates.set_defaults(func=cmd_candidates)

    plan = sub.add_parser("plan")
    plan_options(plan)
    plan.set_defaults(func=cmd_plan)

    plans = sub.add_parser("plans")
    plans.add_argument("--status")
    plans.add_argument("--limit", type=int, default=20)
    plans.set_defaults(func=cmd_plans)

    for name, func in (("explain", cmd_explain), ("approve", cmd_approve),
                       ("execute", cmd_execute), ("report", cmd_report)):
        command = sub.add_parser(name)
        command.add_argument("--plan-id", required=True)
        command.set_defaults(func=func)
    cancel = sub.add_parser("cancel")
    cancel.add_argument("--plan-id", required=True)
    cancel.add_argument("--reason")
    cancel.set_defaults(func=cmd_cancel)

    def evaluation_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--dataset-version", required=True)
        p.add_argument("--model-id", required=True)
        p.add_argument("--budgets", type=float, nargs="+",
                       default=list(evaluation.DEFAULT_BUDGET_FRACTIONS),
                       help="budget fractions of the pool's total estimated cost")

    evaluate = sub.add_parser("evaluate")
    evaluation_options(evaluate)
    evaluate.add_argument("--evaluation-id", required=True)
    evaluate.add_argument("--split", default=SPLIT_TEST,
                          choices=(SPLIT_VALIDATION, SPLIT_TEST, SPLIT_HOLDOUT))
    evaluate.add_argument("--seed", type=int, default=42)
    evaluate.add_argument("--random-repeats", type=int, default=20)
    evaluate.add_argument("--resampling", choices=("NONE", "GROUP_BOOTSTRAP"), default="NONE")
    evaluate.add_argument("--replicates", type=int, default=200)
    evaluate.add_argument("--max-tests", type=int)
    evaluate.add_argument(
        "--feature-availability",
        choices=(evaluation.FEATURES_ONLINE_PARITY, evaluation.FEATURES_EXTENDED_OFFLINE),
        default=evaluation.FEATURES_ONLINE_PARITY,
        help="ONLINE_PARITY (default) uses only what the live planner can see",
    )
    evaluate.add_argument("--risk-weight", type=float, default=1.0)
    evaluate.add_argument("--uncertainty-weight", type=float, default=0.5)
    evaluate.add_argument("--dependency-weight", type=float, default=0.25)
    evaluate.add_argument("--urgency-weight", type=float, default=0.25)
    evaluate.set_defaults(func=cmd_evaluate)

    tune = sub.add_parser("tune")
    evaluation_options(tune)
    tune.add_argument("--top", type=int, default=10)
    tune.set_defaults(func=cmd_tune)

    sub.add_parser("evaluations").set_defaults(func=cmd_evaluations)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    session = SessionLocal()
    try:
        return args.func(session, args)
    except (PolicyError, execution.ExecutionError, planning.PlanningError, ValueError) as exc:
        _print({"error": str(exc)})
        return 2
    finally:
        session.close()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
