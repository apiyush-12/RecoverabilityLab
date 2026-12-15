"""Model artifacts, integrity and activation.

The rules under test: artifacts are written with a checksum and read back
only after it is re-verified; nothing outside the configured models
directory is ever loaded; and a model trained on a fixture dataset cannot
become the operational model no matter how well it scored.
"""
from __future__ import annotations

import json

import joblib
import pytest

from app.ml import registry
from app.ml.config import TrainingConfig, models_root
from app.ml.registry import (
    ARTIFACT_FILES,
    CARD_FILE,
    MODEL_FILE,
    RegistryError,
    activate,
    active_model,
    artifact_path,
    deactivate,
    load_bundle,
    next_version,
    resolve_model_dir,
    save_model,
    verify_artifact,
)
from app.ml.training import train
from app.models.enums import (
    MODEL_ACTIVE,
    MODEL_ARCHIVED,
    MODEL_ORIGIN_FIXTURE,
    MODEL_ORIGIN_RESEARCH,
    MODEL_READY,
)
from tests.ml_helpers import build_fixture_dataset, load_fixture


@pytest.fixture(scope="module")
def trained(request):
    """Trained once: fitting models for every test would dominate the run."""
    directory = build_fixture_dataset(
        request.config.invocation_params.dir / ".ml-registry-fixture"
    )
    return train(
        load_fixture(directory), TrainingConfig(dataset_version="fixture-v1", seed=21)
    )


@pytest.fixture()
def saved(db_session, trained):
    return save_model(db_session, trained, model_version="v001")


def _make_research(db_session, record):
    """Relabel a fixture model as research data, to test the other paths.

    Only a test does this. The real origin comes from the dataset and
    there is no API or CLI that can change it.
    """
    record.origin = MODEL_ORIGIN_RESEARCH
    db_session.commit()
    return record


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def test_model_directory_is_under_the_models_root():
    directory = resolve_model_dir("restore-failure-risk", "v001")
    assert directory.parent == models_root()


@pytest.mark.parametrize(
    "version", ["../escape", "v1/../..", "..", "", "with space", "a" * 50]
)
def test_a_traversing_version_is_refused(version):
    with pytest.raises(RegistryError):
        resolve_model_dir("restore-failure-risk", version)


@pytest.mark.parametrize("name", ["../evil", "name/with/slash", "", "."])
def test_a_traversing_model_name_is_refused(name):
    with pytest.raises(RegistryError):
        resolve_model_dir(name, "v001")


def test_artifact_path_rejects_a_file_outside_the_allowlist(saved):
    with pytest.raises(RegistryError, match="not a model artifact"):
        artifact_path(saved, "../../etc/passwd")


def test_artifact_path_rejects_an_escaping_location(db_session, saved):
    saved.artifact_location = "../../../elsewhere"
    db_session.commit()
    with pytest.raises(RegistryError, match="loaded only from"):
        artifact_path(saved)


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------


def test_save_writes_every_artifact(saved):
    directory = models_root() / saved.artifact_location
    for filename in ARTIFACT_FILES:
        assert (directory / filename).is_file(), filename


def test_save_records_a_checksum(saved):
    assert saved.artifact_checksum
    assert len(saved.artifact_checksum) == 64


def test_saved_model_is_ready_not_active(saved):
    """Training a model does not put it into service."""
    assert saved.status == MODEL_READY
    assert saved.is_active is False
    assert saved.activated_at is None


def test_a_fixture_model_is_registered_as_a_fixture(saved):
    assert saved.origin == MODEL_ORIGIN_FIXTURE


def test_save_records_provenance(saved):
    assert saved.dataset_version == "fixture-v1"
    assert saved.random_seed == 21
    assert json.loads(saved.software_versions)["scikit_learn"]
    assert saved.training_sample_count > 0
    assert saved.positive_sample_count > 0


def test_save_records_the_selection_rationale(saved):
    assert saved.selection_rationale


def test_save_refuses_to_overwrite_an_existing_version(db_session, trained, saved):
    with pytest.raises(RegistryError, match="already exist"):
        save_model(db_session, trained, model_version="v001")


def test_model_card_marks_a_fixture_model(saved):
    card = (models_root() / saved.artifact_location / CARD_FILE).read_text("utf-8")
    assert "fixture" in card.lower()
    assert "cannot be activated" in card.lower()


def test_model_card_states_a_prediction_is_not_a_verification(saved):
    card = (models_root() / saved.artifact_location / CARD_FILE).read_text("utf-8")
    assert "verification" in card.lower()


def test_next_version_increments(db_session, trained):
    assert next_version(db_session, "restore-failure-risk") == "v001"
    save_model(db_session, trained, model_version="v001")
    assert next_version(db_session, "restore-failure-risk") == "v002"


# ---------------------------------------------------------------------------
# Integrity
# ---------------------------------------------------------------------------


def test_verify_accepts_an_untouched_artifact(saved):
    verify_artifact(saved)


def test_verify_detects_a_tampered_artifact(saved):
    """A joblib file executes code on load, so a changed file is refused."""
    path = models_root() / saved.artifact_location / MODEL_FILE
    path.write_bytes(path.read_bytes() + b"tampered")
    with pytest.raises(RegistryError, match="integrity check"):
        verify_artifact(saved)


def test_verify_detects_a_missing_artifact(saved):
    (models_root() / saved.artifact_location / MODEL_FILE).unlink()
    with pytest.raises(RegistryError, match="missing"):
        verify_artifact(saved)


def test_load_refuses_a_tampered_artifact(saved):
    path = models_root() / saved.artifact_location / MODEL_FILE
    path.write_bytes(b"not a model")
    with pytest.raises(RegistryError):
        load_bundle(saved)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def test_bundle_round_trips(saved):
    bundle = load_bundle(saved)
    assert bundle.model_id == saved.model_id
    assert bundle.feature_columns
    assert bundle.estimator is not None


def test_bundle_carries_the_uncertainty_ensemble(saved):
    assert load_bundle(saved).uncertainty_available is True


def test_bundle_carries_the_training_distribution(saved):
    assert load_bundle(saved).distribution is not None


def test_bundle_is_cached_by_checksum(saved):
    first = load_bundle(saved)
    assert load_bundle(saved) is first


def test_a_changed_checksum_invalidates_the_cache(db_session, saved, trained):
    load_bundle(saved)
    second = save_model(db_session, trained, model_version="v002")
    assert load_bundle(second) is not load_bundle(saved)


# ---------------------------------------------------------------------------
# Activation
# ---------------------------------------------------------------------------


def test_a_fixture_model_cannot_be_activated(db_session, saved):
    with pytest.raises(RegistryError, match="cannot be activated"):
        activate(db_session, saved)
    assert saved.is_active is False


def test_the_refusal_explains_what_is_required(db_session, saved):
    with pytest.raises(RegistryError) as excinfo:
        activate(db_session, saved)
    assert "executed backup" in str(excinfo.value)


def test_a_research_model_activates(db_session, saved):
    activated = activate(db_session, _make_research(db_session, saved))
    assert activated.is_active is True
    assert activated.status == MODEL_ACTIVE
    assert activated.activated_at is not None


def test_activation_requires_a_matching_feature_schema(db_session, saved):
    _make_research(db_session, saved)
    saved.feature_schema_version = "0.1"
    db_session.commit()
    with pytest.raises(RegistryError, match="feature schema"):
        activate(db_session, saved)


def test_activation_verifies_the_artifact_first(db_session, saved):
    _make_research(db_session, saved)
    path = models_root() / saved.artifact_location / MODEL_FILE
    path.write_bytes(b"swapped")
    with pytest.raises(RegistryError, match="integrity check"):
        activate(db_session, saved)


def test_only_one_model_is_active_at_a_time(db_session, trained):
    first = _make_research(db_session, save_model(db_session, trained, model_version="v001"))
    second = _make_research(
        db_session, save_model(db_session, trained, model_version="v002")
    )
    activate(db_session, first)
    activate(db_session, second)
    db_session.refresh(first)
    assert first.is_active is False
    assert first.status == MODEL_ARCHIVED
    assert active_model(db_session).model_id == second.model_id


def test_a_previously_approved_model_can_be_reactivated(db_session, trained):
    first = _make_research(db_session, save_model(db_session, trained, model_version="v001"))
    second = _make_research(
        db_session, save_model(db_session, trained, model_version="v002")
    )
    activate(db_session, first)
    activate(db_session, second)
    activate(db_session, first)
    assert active_model(db_session).model_id == first.model_id


def test_deactivation_leaves_no_active_model(db_session, saved):
    _make_research(db_session, saved)
    activate(db_session, saved)
    deactivate(db_session, saved)
    assert active_model(db_session) is None


def test_no_model_is_active_before_anything_is_activated(db_session, saved):
    assert active_model(db_session) is None


def test_activation_is_not_automatic_on_a_better_score(db_session, trained):
    """A newly trained model never displaces the active one by itself."""
    first = _make_research(db_session, save_model(db_session, trained, model_version="v001"))
    activate(db_session, first)
    save_model(db_session, trained, model_version="v002")
    assert active_model(db_session).model_id == first.model_id


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def test_list_models_returns_the_registered_models(db_session, trained):
    save_model(db_session, trained, model_version="v001")
    save_model(db_session, trained, model_version="v002")
    assert len(registry.list_models(db_session)) == 2


def test_get_model_returns_none_for_an_unknown_id(db_session):
    assert registry.get_model(db_session, "ML-9999") is None


def test_artifacts_contain_no_credentials(saved):
    """A bundle carries a model and its metadata, nothing from the environment."""
    payload = joblib.load(models_root() / saved.artifact_location / MODEL_FILE)
    text = json.dumps({k: str(v) for k, v in payload.items()}).lower()
    for secret in ("password", "secret_key", "access_key", "s3://"):
        assert secret not in text
