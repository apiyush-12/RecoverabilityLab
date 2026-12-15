"""Feature extraction tests: schema conformance, time boundaries, missing values.

Every assertion here is Docker-independent. The records are unit-test fixtures,
not research data.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.models.enums import VERIFICATION_FAILED, VERIFICATION_PASSED
from app.research import features, schema
from tests.research_helpers import (
    BASE_TIME,
    make_application,
    make_backup,
    make_verification,
    manifest_for,
    minutes,
)


@pytest.fixture()
def application(db_session):
    return make_application(db_session)


def test_extract_features_produces_exactly_the_declared_columns(db_session, application):
    backup = make_backup(db_session, "BK-RSC-0001")
    row = features.extract_features(db_session, backup, manifest=manifest_for(backup))

    expected = set(schema.predictor_names()) | set(schema.policy_names())
    # "_provenance" documents the history bounds; it is stripped before export.
    assert set(row) - {"_provenance"} == expected


def test_extract_features_never_emits_a_forbidden_column(db_session, application):
    backup = make_backup(db_session, "BK-RSC-0002")
    row = features.extract_features(db_session, backup, manifest=manifest_for(backup))

    row.pop("_provenance", None)
    for column in schema.FORBIDDEN_FEATURE_COLUMNS:
        assert column not in row
    for substring in schema.FORBIDDEN_FEATURE_SUBSTRINGS:
        assert not any(substring in name for name in row)
    assert schema.TARGET_COLUMN not in row


def test_no_history_uses_null_not_an_invented_statistic(db_session, application):
    backup = make_backup(db_session, "BK-RSC-0003")
    history, provenance = features.historical_features(db_session, backup, BASE_TIME)

    assert history["previous_backup_count"] == 0
    assert history["previous_verification_count"] == 0
    assert history["previous_verification_failure_rate"] is None
    assert history["hours_since_last_verification"] is None
    assert provenance["previous_backup_id"] is None
    assert provenance["earlier_verification_count"] == 0


def test_history_only_counts_verifications_finished_before_as_of(db_session, application):
    old = make_backup(
        db_session,
        "BK-RSC-0010",
        started_at=BASE_TIME - timedelta(days=2),
        completed_at=BASE_TIME - timedelta(days=2) + minutes(2),
    )
    make_verification(
        db_session,
        "VR-OLD",
        old,
        status=VERIFICATION_FAILED,
        failure_category="CHECKSUM_MISMATCH",
        queued_at=BASE_TIME - timedelta(days=2) + minutes(5),
        started_at=BASE_TIME - timedelta(days=2) + minutes(6),
        completed_at=BASE_TIME - timedelta(days=2) + minutes(9),
    )
    current = make_backup(db_session, "BK-RSC-0011")

    # A verification that completes in the future must not be visible.
    future = make_backup(
        db_session,
        "BK-RSC-0012",
        started_at=BASE_TIME + timedelta(days=1),
        completed_at=BASE_TIME + timedelta(days=1) + minutes(2),
    )
    make_verification(
        db_session,
        "VR-FUTURE",
        future,
        status=VERIFICATION_PASSED,
        queued_at=BASE_TIME + timedelta(days=1, minutes=5),
        started_at=BASE_TIME + timedelta(days=1, minutes=6),
        completed_at=BASE_TIME + timedelta(days=1, minutes=9),
    )

    history, provenance = features.historical_features(db_session, current, BASE_TIME)

    assert history["previous_verification_count"] == 1
    assert history["previous_verification_failure_rate"] == 1.0
    assert provenance["earlier_verification_ids"] == ["VR-OLD"]
    assert provenance["history_upper_bound_exclusive"] == BASE_TIME.isoformat()
    assert history["hours_since_last_verification"] is not None


def test_a_backups_own_verification_is_excluded_from_its_history(db_session, application):
    backup = make_backup(db_session, "BK-RSC-0020")
    make_verification(
        db_session,
        "VR-OWN",
        backup,
        status=VERIFICATION_FAILED,
        failure_category="CHECKSUM_MISMATCH",
        queued_at=BASE_TIME - minutes(30),
        started_at=BASE_TIME - minutes(29),
        completed_at=BASE_TIME - minutes(28),
    )

    history, _ = features.historical_features(db_session, backup, BASE_TIME)

    assert history["previous_verification_count"] == 0
    assert history["previous_verification_failure_rate"] is None


def test_previous_completed_backup_respects_the_as_of_boundary(db_session, application):
    earlier = make_backup(
        db_session,
        "BK-RSC-0030",
        started_at=BASE_TIME - timedelta(hours=6),
        completed_at=BASE_TIME - timedelta(hours=6) + minutes(2),
    )
    current = make_backup(db_session, "BK-RSC-0031")
    later = make_backup(
        db_session,
        "BK-RSC-0032",
        started_at=BASE_TIME + timedelta(hours=6),
        completed_at=BASE_TIME + timedelta(hours=6) + minutes(2),
    )

    previous = features.previous_completed_backup(db_session, current, BASE_TIME + minutes(5))

    assert previous is not None
    assert previous.backup_id == earlier.backup_id
    assert previous.backup_id != later.backup_id


def test_size_change_against_previous_backup_is_a_percentage(db_session, application):
    make_backup(
        db_session,
        "BK-RSC-0040",
        started_at=BASE_TIME - timedelta(hours=6),
        completed_at=BASE_TIME - timedelta(hours=6) + minutes(2),
        total_size_bytes=10_000,
        database_size_bytes=4_000,
        file_count=10,
    )
    current = make_backup(
        db_session,
        "BK-RSC-0041",
        total_size_bytes=15_000,
        database_size_bytes=6_000,
        file_count=15,
    )

    row = features.extract_features(
        db_session, current, as_of=BASE_TIME + minutes(5), manifest=manifest_for(current)
    )

    assert row["size_change_pct"] == pytest.approx(50.0)
    assert row["file_count_change_pct"] == pytest.approx(50.0)


def test_zero_previous_size_yields_null_rather_than_a_division_error(db_session, application):
    make_backup(
        db_session,
        "BK-RSC-0050",
        started_at=BASE_TIME - timedelta(hours=6),
        completed_at=BASE_TIME - timedelta(hours=6) + minutes(2),
        total_size_bytes=0,
        file_count=0,
    )
    current = make_backup(db_session, "BK-RSC-0051", total_size_bytes=500, file_count=3)

    row = features.extract_features(
        db_session, current, as_of=BASE_TIME + minutes(5), manifest=manifest_for(current)
    )

    assert row["size_change_pct"] is None
    assert row["file_count_change_pct"] is None


def test_deterministic_findings_are_rule_outputs_not_predictors():
    findings = features.deterministic_findings(
        manifest=None,
        manifest_error="manifest could not be parsed",
        manifest_valid=False,
        missing_artifacts=["database/dump.pgdump"],
    )

    assert set(schema.deterministic_names()) <= set(findings)
    assert findings["rule_manifest_unreadable"] is True
    assert findings["rule_artifact_missing"] is True
    assert findings["rule_any_finding"] is True
    # Rule columns are shipped separately from the predictor matrix.
    assert not set(schema.deterministic_names()) & set(schema.predictor_names())


def test_capture_snapshot_round_trips_through_the_database(db_session, application):
    backup = make_backup(db_session, "BK-RSC-0060")
    snapshot = features.capture_snapshot(
        db_session,
        backup,
        verification_id="VR-SNAP",
        scenario_id=None,
        manifest=manifest_for(backup),
    )
    db_session.commit()

    loaded = features.load_snapshot_features(snapshot)

    assert snapshot.feature_schema_version == schema.FEATURE_SCHEMA_VERSION
    assert set(loaded) == set(schema.predictor_names()) | set(schema.policy_names())
    assert snapshot.backup_id == backup.backup_id


def test_missing_value_summary_counts_nulls_for_every_declared_feature():
    name = schema.predictor_names()[0]
    rows = [{name: 1.0}, {name: None}, {}]

    summary = features.missing_value_summary(rows)

    # Every declared feature is reported, present or not: a silently absent
    # column would hide a systematic extraction gap.
    assert set(summary) == set(schema.predictor_names()) | set(schema.policy_names())
    assert summary[name] == 2
