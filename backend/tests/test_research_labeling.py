"""Ground-truth labelling tests.

Labels come from completed verification evidence only. These tests pin the
mapping, the exclusions, and the refusal to let an injected fault decide a
label on its own.
"""
from __future__ import annotations

import json

import pytest

from app.models.enums import (
    EXCLUDE_INFRASTRUCTURE_ERROR,
    EXCLUDE_INTERRUPTED,
    EXCLUDE_NO_FEATURE_SNAPSHOT,
    EXCLUDE_NO_VERIFICATION,
    EXCLUDE_SNAPSHOT_AFTER_VERIFICATION,
    EXCLUDE_VERIFICATION_INCOMPLETE,
    FAILURE_CHECKSUM_MISMATCH,
    FAILURE_INFRA_RECOVERY_DATABASE,
    FAILURE_INFRA_TIMEOUT,
    LABEL_RECOVERABLE,
    LABEL_UNRECOVERABLE,
    SCENARIO_HEALTHY,
    VERIFICATION_ERROR,
    VERIFICATION_FAILED,
    VERIFICATION_INTERRUPTED,
    VERIFICATION_PASSED,
    VERIFICATION_RUNNING,
)
from app.research import features, labeling
from tests.research_helpers import (
    BASE_TIME,
    make_application,
    make_backup,
    make_scenario,
    make_run,
    make_verification,
    manifest_for,
    minutes,
)


@pytest.fixture()
def application(db_session):
    return make_application(db_session)


def _snapshot(db_session, backup, verification_id, *, as_of=None):
    snapshot = features.capture_snapshot(
        db_session,
        backup,
        verification_id=verification_id,
        as_of=as_of,
        manifest=manifest_for(backup),
    )
    db_session.commit()
    return snapshot


# ---------------------------------------------------------------------------
# The mapping itself
# ---------------------------------------------------------------------------


def test_passed_verification_maps_to_label_zero(db_session, application):
    backup = make_backup(db_session, "BK-RSC-1000")
    run = make_verification(db_session, "VR-1000", backup, status=VERIFICATION_PASSED)

    assert labeling.label_for_run(run) == LABEL_RECOVERABLE


def test_failed_verification_maps_to_label_one(db_session, application):
    backup = make_backup(db_session, "BK-RSC-1001")
    run = make_verification(
        db_session,
        "VR-1001",
        backup,
        status=VERIFICATION_FAILED,
        failure_category=FAILURE_CHECKSUM_MISMATCH,
    )

    assert labeling.label_for_run(run) == LABEL_UNRECOVERABLE


@pytest.mark.parametrize(
    ("status", "category", "reason"),
    [
        (VERIFICATION_ERROR, FAILURE_INFRA_RECOVERY_DATABASE, EXCLUDE_INFRASTRUCTURE_ERROR),
        (VERIFICATION_INTERRUPTED, None, EXCLUDE_INTERRUPTED),
        (VERIFICATION_RUNNING, None, EXCLUDE_VERIFICATION_INCOMPLETE),
        (VERIFICATION_FAILED, FAILURE_INFRA_TIMEOUT, EXCLUDE_INFRASTRUCTURE_ERROR),
    ],
)
def test_non_evidential_runs_are_excluded_not_labelled(
    db_session, application, status, category, reason
):
    backup = make_backup(db_session, "BK-RSC-1010")
    run = make_verification(
        db_session, "VR-1010", backup, status=status, failure_category=category
    )

    assert labeling.label_for_run(run) is None
    assert labeling.exclusion_for_run(run) == reason


def test_a_backup_with_no_verification_is_excluded():
    assert labeling.exclusion_for_run(None) == EXCLUDE_NO_VERIFICATION


# ---------------------------------------------------------------------------
# Choosing between runs
# ---------------------------------------------------------------------------


def test_infrastructure_errors_are_ignored_in_favour_of_real_evidence(db_session, application):
    backup = make_backup(db_session, "BK-RSC-1020")
    make_verification(
        db_session,
        "VR-ERR",
        backup,
        status=VERIFICATION_ERROR,
        failure_category=FAILURE_INFRA_RECOVERY_DATABASE,
        queued_at=BASE_TIME + minutes(40),
        started_at=BASE_TIME + minutes(41),
        completed_at=BASE_TIME + minutes(42),
    )
    make_verification(db_session, "VR-OK", backup, status=VERIFICATION_PASSED)

    chosen, conflicting, ignored = labeling.choose_verification(
        labeling.runs_for_backup(db_session, backup.backup_id)
    )

    assert chosen is not None and chosen.verification_id == "VR-OK"
    assert conflicting == []
    assert [entry["verification_id"] for entry in ignored] == ["VR-ERR"]


def test_the_latest_eligible_run_wins_and_disagreement_is_recorded(db_session, application):
    backup = make_backup(db_session, "BK-RSC-1030")
    make_verification(
        db_session,
        "VR-EARLY",
        backup,
        status=VERIFICATION_PASSED,
        queued_at=BASE_TIME + minutes(10),
        started_at=BASE_TIME + minutes(11),
        completed_at=BASE_TIME + minutes(14),
    )
    make_verification(
        db_session,
        "VR-LATE",
        backup,
        status=VERIFICATION_FAILED,
        failure_category=FAILURE_CHECKSUM_MISMATCH,
        queued_at=BASE_TIME + minutes(50),
        started_at=BASE_TIME + minutes(51),
        completed_at=BASE_TIME + minutes(54),
    )

    chosen, conflicting, _ = labeling.choose_verification(
        labeling.runs_for_backup(db_session, backup.backup_id)
    )

    assert chosen is not None and chosen.verification_id == "VR-LATE"
    assert [entry["verification_id"] for entry in conflicting] == ["VR-EARLY"]


def test_a_backup_verified_many_times_still_produces_one_decision(db_session, application):
    backup = make_backup(db_session, "BK-RSC-1040")
    for index in range(4):
        make_verification(
            db_session,
            f"VR-REPEAT-{index}",
            backup,
            status=VERIFICATION_PASSED,
            queued_at=BASE_TIME + minutes(20 + index),
            started_at=BASE_TIME + minutes(21 + index),
            completed_at=BASE_TIME + minutes(24 + index),
        )
    _snapshot(db_session, backup, None, as_of=BASE_TIME + minutes(5))

    decision = labeling.decide(db_session, backup)

    assert decision.included is True
    assert decision.label == LABEL_RECOVERABLE
    assert decision.verification.verification_id == "VR-REPEAT-3"


# ---------------------------------------------------------------------------
# Snapshot requirements
# ---------------------------------------------------------------------------


def test_a_backup_without_a_snapshot_is_excluded(db_session, application):
    backup = make_backup(db_session, "BK-RSC-1050")
    make_verification(db_session, "VR-1050", backup, status=VERIFICATION_PASSED)

    decision = labeling.decide(db_session, backup)

    assert decision.included is False
    assert decision.exclusion_reason == EXCLUDE_NO_FEATURE_SNAPSHOT


def test_a_snapshot_taken_after_verification_started_is_excluded(db_session, application):
    backup = make_backup(db_session, "BK-RSC-1060")
    run = make_verification(db_session, "VR-1060", backup, status=VERIFICATION_PASSED)
    # Captured after the verification began: it could already reflect the result.
    _snapshot(db_session, backup, run.verification_id, as_of=BASE_TIME + minutes(20))

    decision = labeling.decide(db_session, backup)

    assert decision.included is False
    assert decision.exclusion_reason == EXCLUDE_SNAPSHOT_AFTER_VERIFICATION


def test_a_snapshot_taken_before_verification_is_accepted(db_session, application):
    backup = make_backup(db_session, "BK-RSC-1070")
    run = make_verification(db_session, "VR-1070", backup, status=VERIFICATION_PASSED)
    _snapshot(db_session, backup, run.verification_id, as_of=BASE_TIME + minutes(5))

    decision = labeling.decide(db_session, backup)

    assert decision.included is True
    assert decision.label == LABEL_RECOVERABLE


# ---------------------------------------------------------------------------
# Expected versus actual
# ---------------------------------------------------------------------------


def test_expected_outcome_never_overrides_the_observed_one(db_session, application):
    make_run(db_session, "RR-0001")
    backup = make_backup(db_session, "BK-RSC-1080")
    scenario = make_scenario(
        db_session,
        "RS-0001-0000",
        scenario_type=SCENARIO_HEALTHY,
        expected_outcome=VERIFICATION_PASSED,
        backup_id=backup.backup_id,
    )
    run = make_verification(
        db_session,
        "VR-1080",
        backup,
        status=VERIFICATION_FAILED,
        failure_category=FAILURE_CHECKSUM_MISMATCH,
    )

    labeling.record_scenario_outcome(db_session, scenario, run)

    assert scenario.expected_outcome == VERIFICATION_PASSED
    assert scenario.actual_outcome == VERIFICATION_FAILED
    assert scenario.outcome_matched_expectation is False
    assert "expected PASSED, observed FAILED" in (scenario.notes or "")


def test_outcome_record_carries_the_measurements_not_the_features(db_session, application):
    backup = make_backup(db_session, "BK-RSC-1090")
    run = make_verification(db_session, "VR-1090", backup, status=VERIFICATION_PASSED)

    record = labeling.outcome_record(run, LABEL_RECOVERABLE)

    assert record["label"] == LABEL_RECOVERABLE
    assert record["restore_failed"] == 0
    assert record["verification_status"] == VERIFICATION_PASSED
    assert "total_verification_duration_seconds" in record


def test_conflicts_document_is_json_or_none(db_session, application):
    backup = make_backup(db_session, "BK-RSC-1100")
    make_verification(db_session, "VR-1100", backup, status=VERIFICATION_PASSED)
    _snapshot(db_session, backup, None, as_of=BASE_TIME + minutes(5))

    clean = labeling.decide(db_session, backup)
    assert labeling.conflicts_document(clean) is None

    make_verification(
        db_session,
        "VR-1101",
        backup,
        status=VERIFICATION_ERROR,
        failure_category=FAILURE_INFRA_TIMEOUT,
        queued_at=BASE_TIME + minutes(60),
        started_at=BASE_TIME + minutes(61),
        completed_at=BASE_TIME + minutes(62),
    )
    noisy = labeling.decide(db_session, backup)
    document = labeling.conflicts_document(noisy)

    assert document is not None
    assert json.loads(document)["ignored"][0]["verification_id"] == "VR-1101"
