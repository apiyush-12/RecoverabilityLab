"""Fault-injection boundary tests.

These cover the parts of fixture construction that need no object storage:
naming, namespace confinement, and the corruption primitive. The storage
round trip itself is Docker-dependent and is exercised by
``scripts/verify_phase4.py`` against running infrastructure.
"""
from __future__ import annotations

import pytest

from app.models.enums import (
    FAULT_SEVERITY_HIGH,
    FAULT_SEVERITY_LOW,
    FAULT_SEVERITY_MEDIUM,
    RESEARCH_BACKUP_ID_PREFIX,
)
from app.research import fixtures


# ---------------------------------------------------------------------------
# Namespace confinement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "prefix",
    [
        "invoice-management/BK-0001",
        "company-invoices/invoices",
        "research",
        "researchx/fixtures/RS-1",
        "../research/fixtures/RS-1",
        "",
    ],
)
def test_writing_outside_the_research_namespace_is_refused(prefix):
    with pytest.raises(fixtures.FixtureError):
        fixtures._assert_research_prefix(prefix)


@pytest.mark.parametrize(
    "prefix",
    ["research/fixtures/RS-0001-0000/20260101T000000Z", "research/faults/RS-1/x"],
)
def test_the_research_namespace_is_allowed(prefix):
    fixtures._assert_research_prefix(prefix)


def test_fixture_prefix_lands_under_the_fixture_root():
    prefix = fixtures.fixture_prefix("RS-0001-0000")

    assert prefix.startswith(f"{fixtures.FIXTURE_ROOT}/RS-0001-0000/")
    fixtures._assert_research_prefix(prefix)


def test_environment_fault_fixtures_use_a_separate_root():
    prefix = fixtures.fixture_prefix("RS-0001-0001", fault_environment=True)

    assert prefix.startswith(f"{fixtures.FAULT_ROOT}/RS-0001-0001/")
    assert not prefix.startswith(f"{fixtures.FIXTURE_ROOT}/")


@pytest.mark.parametrize(
    "scenario_id",
    ["../escape", "RS/0001", "RS 0001", "", ".hidden", "x" * 80, "RS-0001;DROP"],
)
def test_an_unsafe_scenario_identifier_is_refused(scenario_id):
    with pytest.raises(fixtures.FixtureError):
        fixtures.fixture_prefix(scenario_id)
    with pytest.raises(fixtures.FixtureError):
        fixtures.fixture_backup_id(scenario_id, "corrupt")


def test_fixture_backup_ids_carry_the_research_prefix():
    backup_id = fixtures.fixture_backup_id("RS-0001-0000", "corrupt")

    assert backup_id.startswith(RESEARCH_BACKUP_ID_PREFIX)
    assert "RS-0001-0000" in backup_id


# ---------------------------------------------------------------------------
# The corruption primitive
# ---------------------------------------------------------------------------


def test_corruption_preserves_length_and_changes_content():
    body = bytes(range(256)) * 40

    damaged = fixtures.corrupt_bytes(body, severity=FAULT_SEVERITY_MEDIUM, seed=7)

    assert len(damaged) == len(body)
    assert damaged != body


def test_corruption_is_deterministic_for_a_seed():
    body = bytes(range(256)) * 40

    first = fixtures.corrupt_bytes(body, severity=FAULT_SEVERITY_MEDIUM, seed=7)
    second = fixtures.corrupt_bytes(body, severity=FAULT_SEVERITY_MEDIUM, seed=7)
    other = fixtures.corrupt_bytes(body, severity=FAULT_SEVERITY_MEDIUM, seed=8)

    assert first == second
    assert first != other


@pytest.mark.parametrize(
    ("severity", "expected"),
    [(FAULT_SEVERITY_LOW, 1), (FAULT_SEVERITY_MEDIUM, 64), (FAULT_SEVERITY_HIGH, 4096)],
)
def test_severity_controls_how_many_bytes_change(severity, expected):
    body = bytes(256) * 100

    damaged = fixtures.corrupt_bytes(body, severity=severity, seed=3)

    changed = sum(1 for original, new in zip(body, damaged) if original != new)
    assert changed == expected


def test_corruption_leaves_the_leading_bytes_intact():
    body = b"%PDF-1.7\n" + bytes(range(256)) * 40

    damaged = fixtures.corrupt_bytes(body, severity=FAULT_SEVERITY_LOW, seed=1)

    # The file still looks like its format: the damage is not detectable
    # from the magic number alone.
    assert damaged[:9] == body[:9]


def test_a_file_too_small_to_corrupt_is_an_error():
    with pytest.raises(fixtures.FixtureError):
        fixtures.corrupt_bytes(b"tiny", severity=FAULT_SEVERITY_HIGH, seed=1)


# ---------------------------------------------------------------------------
# Registration rules
# ---------------------------------------------------------------------------


def test_registering_a_fixture_without_the_research_prefix_is_refused(db_session):
    from tests.research_helpers import make_application, make_backup

    application = make_application(db_session)
    source = make_backup(db_session, "BK-RSC-SRC")

    with pytest.raises(fixtures.FixtureError):
        fixtures.register_fixture_backup(
            db_session,
            backup_id="BK-0099",  # a production-shaped id
            application=application,
            prefix="research/fixtures/RS-0001-0000/x",
            manifest={},
            source_backup=source,
        )


def test_registering_a_fixture_outside_the_research_namespace_is_refused(db_session):
    from tests.research_helpers import make_application, make_backup

    application = make_application(db_session)
    source = make_backup(db_session, "BK-RSC-SRC2")

    with pytest.raises(fixtures.FixtureError):
        fixtures.register_fixture_backup(
            db_session,
            backup_id="BK-RSC-corrupt-RS-0001-0000",
            application=application,
            prefix="invoice-management/BK-0001",
            manifest={},
            source_backup=source,
        )


def test_deleting_objects_outside_the_research_namespace_is_refused():
    with pytest.raises(fixtures.FixtureError):
        fixtures.delete_fixture_objects("invoice-management/BK-0001")


def test_fixture_size_ceilings_are_bounded():
    # A runaway fixture cannot consume the repository.
    assert fixtures.MAX_FIXTURE_BYTES <= 1024 * 1024 * 1024
    assert fixtures.MAX_SINGLE_OBJECT_BYTES < fixtures.MAX_FIXTURE_BYTES
