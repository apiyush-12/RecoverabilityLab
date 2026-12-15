"""The training and inference command line.

The CLI is the only way to train, so the refusals matter: a missing or
invalid dataset must stop the command with a non-zero exit and an
explanation, never fall back to anything it made up itself.
"""
from __future__ import annotations

import json

import pytest

from app.ml import registry
from app.ml.cli import build_parser, main
from app.ml.config import TrainingConfig, load_training_config
from app.ml.registry import save_model
from app.ml.training import train
from app.models.enums import MODEL_ORIGIN_RESEARCH
from tests.ml_helpers import build_fixture_dataset, load_fixture

CONFIG_PATH = "app/ml/configs/default_training.json"


@pytest.fixture(scope="module")
def trained(request):
    directory = build_fixture_dataset(
        request.config.invocation_params.dir / ".ml-cli-fixture"
    )
    return train(
        load_fixture(directory), TrainingConfig(dataset_version="fixture-v1", seed=23)
    )


def _run(argv: list[str], capsys) -> tuple[int, dict]:
    code = main(argv)
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else {}


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_a_subcommand_is_required():
    with pytest.raises(SystemExit):
        build_parser().parse_args([])


def test_an_unknown_subcommand_is_rejected():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["retrain-everything"])


def test_train_accepts_a_config_path():
    args = build_parser().parse_args(["train", "--config", CONFIG_PATH])
    assert args.config == CONFIG_PATH


def test_train_accepts_a_dataset_version():
    args = build_parser().parse_args(["train", "--dataset-version", "v1"])
    assert args.dataset_version == "v1"


def test_predict_requires_a_backup_id():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["predict"])


# ---------------------------------------------------------------------------
# The bundled configuration
# ---------------------------------------------------------------------------


def test_the_bundled_training_config_parses():
    config = load_training_config(CONFIG_PATH)
    assert config.model_name == "restore-failure-risk"
    assert config.selection_metric == "average_precision"


def test_the_bundled_config_does_not_select_on_accuracy():
    assert load_training_config(CONFIG_PATH).selection_metric != "accuracy"


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def test_status_reports_no_model(capsys):
    code, payload = _run(["status"], capsys)
    assert code == 0
    assert payload["prediction_available"] is False
    assert payload["empty_state_message"]


def test_training_without_a_dataset_fails_rather_than_inventing_one(capsys):
    code, payload = _run(["train", "--dataset-version", "does-not-exist"], capsys)
    assert code == 2
    assert payload["trained"] is False
    assert payload["error"]
    assert "research" in payload["remedy"].lower()


def test_validating_a_missing_dataset_fails(capsys):
    code, payload = _run(["dataset", "--version", "nope"], capsys)
    assert code == 2
    assert payload["valid"] is False


def test_models_lists_nothing_at_first(capsys):
    code, payload = _run(["models"], capsys)
    assert code == 0
    assert payload["models"] == []


def test_models_lists_a_registered_model(db_session, trained, capsys):
    record = save_model(db_session, trained, model_version="v001")
    code, payload = _run(["models"], capsys)
    assert code == 0
    assert payload["models"][0]["model_id"] == record.model_id


def test_evaluate_prints_the_recorded_metrics(db_session, trained, capsys):
    record = save_model(db_session, trained, model_version="v001")
    code, payload = _run(["evaluate", "--model-id", record.model_id], capsys)
    assert code == 0
    assert payload["validation_metrics"]["partition"] == "validation"


def test_evaluate_fails_for_an_unknown_model(capsys):
    code, payload = _run(["evaluate", "--model-id", "ML-9999"], capsys)
    assert code == 2
    assert "not found" in payload["error"]


def test_compare_prints_a_table(db_session, trained, capsys):
    save_model(db_session, trained, model_version="v001")
    code, payload = _run(["compare"], capsys)
    assert code == 0
    assert payload["ranked_by"] == "average_precision"


def test_activating_a_fixture_model_fails(db_session, trained, capsys):
    record = save_model(db_session, trained, model_version="v001")
    code, payload = _run(["activate", "--model-id", record.model_id], capsys)
    assert code == 2
    assert payload["activated"] is False
    assert "cannot be activated" in payload["error"]


def test_activating_a_research_model_succeeds(db_session, trained, capsys):
    record = save_model(db_session, trained, model_version="v001")
    record.origin = MODEL_ORIGIN_RESEARCH
    db_session.commit()
    code, payload = _run(["activate", "--model-id", record.model_id], capsys)
    assert code == 0
    assert payload["is_active"] is True


def test_verify_artifact_passes_for_an_untouched_model(db_session, trained, capsys):
    record = save_model(db_session, trained, model_version="v001")
    code, payload = _run(["verify-artifact", "--model-id", record.model_id], capsys)
    assert code == 0
    assert payload["intact"] is True


def test_verify_artifact_detects_tampering(db_session, trained, capsys):
    from app.ml.config import models_root
    from app.ml.registry import MODEL_FILE

    record = save_model(db_session, trained, model_version="v001")
    path = models_root() / record.artifact_location / MODEL_FILE
    path.write_bytes(b"tampered")
    code, payload = _run(["verify-artifact", "--model-id", record.model_id], capsys)
    assert code == 2
    assert payload["intact"] is False


def test_predict_fails_for_an_unknown_backup(capsys):
    code, payload = _run(["predict", "--backup-id", "BK-NOPE"], capsys)
    assert code == 2
    assert "not found" in payload["error"]


def test_predict_reports_no_model_rather_than_a_number(completed_backup, capsys):
    code, payload = _run(["predict", "--backup-id", completed_backup.backup_id], capsys)
    assert code == 0
    assert payload["prediction_status"] == "MODEL_UNAVAILABLE"
    assert payload["failure_probability"] is None


def test_predict_uses_the_active_model(db_session, completed_backup, trained, capsys):
    record = save_model(db_session, trained, model_version="v001")
    record.origin = MODEL_ORIGIN_RESEARCH
    db_session.commit()
    registry.activate(db_session, record)
    code, payload = _run(["predict", "--backup-id", completed_backup.backup_id], capsys)
    assert code == 0
    assert payload["prediction_status"] == "AVAILABLE"
    assert payload["failure_probability"] is not None
