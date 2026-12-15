"""Training and inference command line.

Run inside the backend container, which is the only place that has both
the control plane database and the research dataset volume:

    docker compose exec backend python -m app.ml.cli status
    docker compose exec backend python -m app.ml.cli dataset --version v1
    docker compose exec backend python -m app.ml.cli train --dataset-version v1
    docker compose exec backend python -m app.ml.cli train --config app/ml/configs/default_training.json
    docker compose exec backend python -m app.ml.cli models
    docker compose exec backend python -m app.ml.cli evaluate --model-id ML-0001
    docker compose exec backend python -m app.ml.cli compare
    docker compose exec backend python -m app.ml.cli activate --model-id ML-0001
    docker compose exec backend python -m app.ml.cli predict --backup-id BK-0001

Training lives here rather than behind an HTTP endpoint on purpose: it
reads a dataset from disk, runs for minutes, and writes artifacts that
later execute code when loaded. That is an operator action.

``dataset`` validates without training, so a dataset can be checked
before anyone spends time fitting models on it.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.ml import registry, service
from app.ml.config import ConfigError, TrainingConfig, load_training_config
from app.ml.dataset import DatasetError, load_dataset, validate_for_training
from app.ml.training import TrainingError, train
from app.models import Backup
from app.models.enums import MODEL_ORIGIN_RESEARCH

logger = logging.getLogger("control_plane.ml.cli")

CONFIG_DIR = Path(__file__).resolve().parent / "configs"


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, default=str))


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_status(session: Session, args: argparse.Namespace) -> int:
    _print(service.status(session))
    return 0


def cmd_dataset(session: Session, args: argparse.Namespace) -> int:
    """Load and validate a dataset without training anything."""
    try:
        dataset = load_dataset(session, args.version)
        validate_for_training(dataset)
    except DatasetError as exc:
        _print({"dataset_version": args.version, "valid": False, "error": str(exc)})
        return 2
    _print(
        {
            "dataset_version": dataset.dataset_version,
            "valid": True,
            "summary": dataset.summary(),
            "warnings": dataset.warnings,
        }
    )
    return 0


def _training_config(args: argparse.Namespace) -> TrainingConfig:
    if args.config:
        config = load_training_config(Path(args.config))
        if args.dataset_version:
            config.dataset_version = args.dataset_version
    else:
        if not args.dataset_version:
            raise ConfigError("either --config or --dataset-version is required")
        config = TrainingConfig(dataset_version=args.dataset_version)
    if args.seed is not None:
        config.seed = args.seed
    if args.model_name:
        config.model_name = args.model_name
    if args.selection_metric:
        config.selection_metric = args.selection_metric
    return config


def cmd_train(session: Session, args: argparse.Namespace) -> int:
    try:
        config = _training_config(args)
    except ConfigError as exc:
        _print({"trained": False, "error": str(exc)})
        return 2

    try:
        dataset = load_dataset(
            session,
            config.dataset_version,
            include_policy_features=config.include_policy_features,
        )
    except DatasetError as exc:
        # No fallback, no synthetic rows. A missing or invalid dataset is
        # the end of the command.
        _print(
            {
                "trained": False,
                "error": str(exc),
                "remedy": "Generate a validated research dataset with "
                "`python -m research.cli generate` and export it before training.",
            }
        )
        return 2

    try:
        result = train(dataset, config)
    except (TrainingError, DatasetError) as exc:
        _print({"trained": False, "error": str(exc)})
        return 2

    if args.dry_run:
        _print({"trained": True, "registered": False, "report": result.report()})
        return 0

    try:
        record = registry.save_model(session, result, notes=args.notes)
    except registry.RegistryError as exc:
        _print({"trained": True, "registered": False, "error": str(exc)})
        return 2

    payload = {
        "trained": True,
        "registered": True,
        "model_id": record.model_id,
        "model_version": record.model_version,
        "origin": record.origin,
        "status": record.status,
        "is_active": record.is_active,
        "selection_rationale": record.selection_rationale,
        "warnings": result.warnings,
        "next_step": (
            f"Review the metrics, then activate with "
            f"`python -m app.ml.cli activate --model-id {record.model_id}`"
            if record.origin == MODEL_ORIGIN_RESEARCH
            else "This model was trained on a fixture dataset and cannot be "
            "activated. It exists only to exercise the pipeline."
        ),
    }
    _print(payload)
    return 0


def cmd_models(session: Session, args: argparse.Namespace) -> int:
    _print({"models": service.list_models(session, limit=args.limit)})
    return 0


def cmd_evaluate(session: Session, args: argparse.Namespace) -> int:
    try:
        record = service.get_model_or_error(session, args.model_id)
    except service.MLServiceError as exc:
        _print({"error": str(exc)})
        return 2
    _print(service.model_metrics(record))
    return 0


def cmd_compare(session: Session, args: argparse.Namespace) -> int:
    _print(service.compare_models(session, limit=args.limit))
    return 0


def cmd_activate(session: Session, args: argparse.Namespace) -> int:
    try:
        _print(service.activate_model(session, args.model_id))
    except service.MLServiceError as exc:
        _print({"activated": False, "error": str(exc)})
        return 2
    return 0


def cmd_deactivate(session: Session, args: argparse.Namespace) -> int:
    try:
        _print(service.deactivate_model(session, args.model_id))
    except service.MLServiceError as exc:
        _print({"deactivated": False, "error": str(exc)})
        return 2
    return 0


def cmd_predict(session: Session, args: argparse.Namespace) -> int:
    backup = session.get(Backup, args.backup_id)
    if backup is None:
        _print({"error": f"backup {args.backup_id} was not found"})
        return 2
    _print(service.predict_backup(session, backup))
    return 0


def cmd_verify_artifact(session: Session, args: argparse.Namespace) -> int:
    """Re-check a registered model's artifact against its stored checksum."""
    try:
        record = service.get_model_or_error(session, args.model_id)
        registry.verify_artifact(record)
    except (service.MLServiceError, registry.RegistryError) as exc:
        _print({"model_id": args.model_id, "intact": False, "error": str(exc)})
        return 2
    _print({"model_id": args.model_id, "intact": True})
    return 0


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.ml.cli",
        description="Train, inspect, activate and apply restore-failure risk models.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="Show whether risk prediction is available")

    dataset = sub.add_parser("dataset", help="Validate a dataset without training")
    dataset.add_argument("--version", required=True, help="Dataset version, e.g. v1")

    train_parser = sub.add_parser("train", help="Train and register a model")
    train_parser.add_argument("--config", help="Path to a training configuration JSON")
    train_parser.add_argument("--dataset-version", help="Dataset version, e.g. v1")
    train_parser.add_argument("--seed", type=int, help="Override the random seed")
    train_parser.add_argument("--model-name", help="Override the model name")
    train_parser.add_argument(
        "--selection-metric", help="Override the model selection metric"
    )
    train_parser.add_argument("--notes", help="Free-text note stored with the model")
    train_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Train and print the report without writing artifacts or registering",
    )

    models = sub.add_parser("models", help="List registered models")
    models.add_argument("--limit", type=int, default=50)

    evaluate = sub.add_parser("evaluate", help="Show one model's recorded metrics")
    evaluate.add_argument("--model-id", required=True)

    compare = sub.add_parser("compare", help="Compare registered models")
    compare.add_argument("--limit", type=int, default=20)

    activate = sub.add_parser("activate", help="Make a model operational")
    activate.add_argument("--model-id", required=True)

    deactivate = sub.add_parser("deactivate", help="Stand the active model down")
    deactivate.add_argument("--model-id", required=True)

    predict = sub.add_parser("predict", help="Predict risk for one backup")
    predict.add_argument("--backup-id", required=True)

    verify = sub.add_parser(
        "verify-artifact", help="Re-check a model artifact's checksum"
    )
    verify.add_argument("--model-id", required=True)

    return parser


HANDLERS = {
    "status": cmd_status,
    "dataset": cmd_dataset,
    "train": cmd_train,
    "models": cmd_models,
    "evaluate": cmd_evaluate,
    "compare": cmd_compare,
    "activate": cmd_activate,
    "deactivate": cmd_deactivate,
    "predict": cmd_predict,
    "verify-artifact": cmd_verify_artifact,
}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = build_parser().parse_args(argv)
    handler = HANDLERS[args.command]
    session = SessionLocal()
    try:
        return handler(session, args)
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
