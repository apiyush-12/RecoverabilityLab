"""The dataset-generation pipeline.

One scenario at a time, each one: generate a workload, apply its controlled
fault, capture a backup with the **real** Phase 2 engine, freeze the
pre-verification features, run the **real** Phase 3 verification, and record
what actually happened.

Several things here are deliberate rather than incidental.

**No second backup or restore implementation.** Everything goes through the
control plane API. If the research pipeline had its own capture path, a
dataset generated from it would describe that path and not the system under
study.

**The label is never assumed.** The runner knows what fault it injected and
never writes that down as an outcome. It asks the control plane to copy the
verification's real verdict onto the scenario, and a disagreement with the
expectation is preserved for investigation.

**Failures of the runner are not failures of the backup.** If generation,
capture or the lab itself goes wrong, the scenario is recorded as FAILED or
excluded -- never as a confirmed recovery failure, which would put a
fabricated positive into the training data.

**Workload regeneration is seeded by the group, not the scenario.** Every
scenario in a workload group regenerates the same workload from the same
seed, so the group really is one lineage and the splitter's group isolation
means something.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from rlab_shared.research_config import (
    FIXTURE_SCENARIO_TYPES,
    ResearchConfig,
    derive_seed,
    workload_shape,
)

from research import faults, workload
from research.control_plane import (
    ControlPlaneClient,
    ControlPlaneConflict,
    ControlPlaneError,
    TimeoutError_,
)
from research.safety import OwnershipError, sanitize
from research.settings import get_settings

logger = logging.getLogger("research.runner")

# Scenario types whose fault is applied to the application state, before a
# backup is taken.
STATE_FAULT_TYPES = (
    "MISSING_REFERENCED_OBJECT",
    "INVALID_PDF",
    "SCHEMA_INCOMPATIBILITY",
)
HEALTHY_TYPES = ("HEALTHY", "UNUSUAL_BUT_HEALTHY")

FIXTURE_KINDS = {
    "CORRUPTED_BACKUP_ARTIFACT": "CORRUPTED_BACKUP_ARTIFACT",
    "TEMPORAL_MISMATCH": "TEMPORAL_MISMATCH",
    "VERIFICATION_INFRASTRUCTURE_ERROR": "VERIFICATION_INFRASTRUCTURE_ERROR",
}


class RunnerError(RuntimeError):
    """Raised when the run itself cannot continue."""


class BudgetExceeded(RunnerError):
    """Raised when a configured storage or duration limit is reached."""


@dataclass
class GroupState:
    """What a workload group has produced so far, within this process."""

    workload_seed: int
    baseline_backup_id: str | None = None
    second_backup_id: str | None = None
    generated: bool = False


@dataclass
class RunState:
    run_id: str
    config: ResearchConfig
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    bytes_generated: int = 0
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    groups: dict[str, GroupState] = field(default_factory=dict)

    @property
    def elapsed_minutes(self) -> float:
        return (datetime.now(timezone.utc) - self.started_at).total_seconds() / 60.0


class ResearchRunner:
    """Executes one research run, scenario by scenario."""

    def __init__(self, client: ControlPlaneClient | None = None) -> None:
        self.settings = get_settings()
        self.client = client or ControlPlaneClient()
        self._engine = None
        self._storage = None

    # -- lazily built, so a dry run needs no research infrastructure -------

    @property
    def engine(self):
        if self._engine is None:
            self._engine = workload.build_engine()
        return self._engine

    @property
    def storage(self):
        if self._storage is None:
            self._storage = workload.build_storage_client()
        return self._storage

    # -- preflight ---------------------------------------------------------

    def preflight(self) -> dict[str, Any]:
        """Refuse to start unless research mode is on at both ends."""
        if not self.settings.research_mode_enabled:
            raise RunnerError(
                "research mode is disabled in this runner. Set "
                "RESEARCH_MODE_ENABLED=true before generating a dataset."
            )
        status = self.client.research_status()
        if not status.get("generation_available"):
            raise RunnerError(
                f"the control plane refuses research operations: {status.get('reason')}"
            )
        return status

    def ensure_application(self) -> str:
        """Register the research application if it is not registered yet.

        One registration, reused by every scenario. Its connection
        references point only at research resources, which is what stops a
        research backup from ever capturing the demonstration application.
        """
        application_id = self.settings.research_application_id
        existing = {app["application_id"] for app in self.client.list_applications()}
        if application_id in existing:
            return application_id
        self.client.register_application(
            {
                "application_id": application_id,
                "name": self.settings.research_application_name,
                "description": (
                    "Disposable synthetic workload used for research dataset "
                    "generation. Not a protected production application."
                ),
                "environment": "development",
                "criticality": "low",
                "database_type": "postgresql",
                "database_connection_ref": self.settings.research_database_connection_ref,
                "storage_type": "s3_compatible",
                "storage_connection_ref": self.settings.research_storage_connection_ref,
                "storage_bucket": self.settings.research_s3_bucket,
                "health_check_ref": self.settings.research_health_check_ref,
            }
        )
        logger.info(
            "Research application registered",
            extra={"context": {"application_id": application_id}},
        )
        return application_id

    # -- the run -----------------------------------------------------------

    def execute(self, run_id: str, config: ResearchConfig) -> dict[str, Any]:
        """Run every unfinished scenario, in plan order."""
        self.preflight()
        application_id = self.ensure_application()
        state = RunState(run_id=run_id, config=config)

        scenarios = [
            scenario
            for scenario in self.client.list_scenarios(run_id)
            if scenario["status"] in ("PENDING", "GENERATING", "BACKING_UP", "VERIFYING")
        ]
        logger.info(
            "Research run starting",
            extra={
                "context": {
                    "research_run_id": run_id,
                    "scenarios_to_execute": len(scenarios),
                }
            },
        )

        terminal_status = "COMPLETED"
        error_message: str | None = None
        try:
            for scenario in scenarios:
                self._check_budget(state)
                self._execute_scenario(state, scenario, application_id)
                time.sleep(self.settings.inter_scenario_pause_seconds)
        except BudgetExceeded as exc:
            terminal_status = "COMPLETED"
            error_message = (
                f"stopped early: {exc}. Scenarios already completed remain valid."
            )
            logger.warning("Research run stopped on a budget limit: %s", exc)
        except KeyboardInterrupt:
            terminal_status = "CANCELLED"
            error_message = "interrupted by the operator"
            logger.warning("Research run interrupted by the operator")
        except (ControlPlaneError, RunnerError) as exc:
            terminal_status = "FAILED"
            error_message = sanitize(str(exc))
            logger.error("Research run failed: %s", error_message)

        if config.cleanup_policy == "AFTER_RUN":
            self._cleanup_run(run_id)

        self.client.finish_run(
            run_id,
            status=terminal_status,
            error_message=error_message,
            generated_bytes=state.bytes_generated,
        )
        return {
            "research_run_id": run_id,
            "status": terminal_status,
            "completed": state.completed,
            "failed": state.failed,
            "skipped": state.skipped,
            "bytes_generated": state.bytes_generated,
            "error_message": error_message,
        }

    def _check_budget(self, state: RunState) -> None:
        limits = state.config.limits
        if state.bytes_generated / (1024 * 1024) > limits.max_storage_mb:
            raise BudgetExceeded(
                f"generated {state.bytes_generated / 1048576:.1f} MB, above the "
                f"{limits.max_storage_mb} MB limit"
            )
        if state.elapsed_minutes > limits.max_duration_minutes:
            raise BudgetExceeded(
                f"ran for {state.elapsed_minutes:.1f} minutes, above the "
                f"{limits.max_duration_minutes} minute limit"
            )

    # -- one scenario ------------------------------------------------------

    def _execute_scenario(
        self, state: RunState, scenario: dict[str, Any], application_id: str
    ) -> None:
        scenario_id = scenario["scenario_id"]
        scenario_type = scenario["scenario_type"]
        group_id = scenario["workload_group_id"]
        severity = scenario["fault_severity"]
        seed = scenario["generation_seed"]

        logger.info(
            "Scenario starting",
            extra={
                "context": {
                    "scenario_id": scenario_id,
                    "scenario_type": scenario_type,
                    "workload_group_id": group_id,
                    "profile": scenario["workload_profile"],
                }
            },
        )
        self.client.update_scenario(scenario_id, status="GENERATING", started=True)

        try:
            backup_id = self._prepare_backup(
                state, scenario, application_id, group_id, scenario_type, severity, seed
            )
        except (
            workload.WorkloadError,
            faults.FaultInjectionError,
            OwnershipError,
            ControlPlaneConflict,
            TimeoutError_,
        ) as exc:
            # Setup failed. That is a fact about this run, not about any
            # backup, so no label is produced from it.
            self._fail_scenario(scenario_id, "SCENARIO_NOT_COMPLETED", str(exc))
            state.failed += 1
            return
        except ControlPlaneError as exc:
            self._fail_scenario(scenario_id, "SCENARIO_NOT_COMPLETED", str(exc))
            state.failed += 1
            return

        if backup_id is None:
            state.skipped += 1
            return

        # Freeze the features, then verify. The control plane does both in
        # one call so the ordering cannot be got wrong from here.
        self.client.update_scenario(scenario_id, status="VERIFYING")
        try:
            accepted = self.client.verify_scenario(scenario_id, backup_id)
            run = self.client.wait_for_verification(
                accepted["verification_id"],
                timeout=self.settings.verification_timeout_seconds,
                poll=self.settings.verification_poll_seconds,
            )
        except (ControlPlaneError, TimeoutError_) as exc:
            self._fail_scenario(scenario_id, "VERIFICATION_INCOMPLETE", str(exc))
            state.failed += 1
            return

        # The outcome is read back from the verification, never asserted.
        recorded = self.client.record_outcome(scenario_id)
        matched = recorded.get("outcome_matched_expectation")
        logger.info(
            "Scenario finished",
            extra={
                "context": {
                    "scenario_id": scenario_id,
                    "expected": scenario["expected_outcome"],
                    "observed": run.get("status"),
                    "failure_category": run.get("failure_category"),
                    "matched_expectation": matched,
                    "excluded": recorded.get("exclusion_reason"),
                }
            },
        )
        if matched is False:
            logger.warning(
                "Scenario outcome did not match its expectation; both are kept for "
                "investigation",
                extra={
                    "context": {
                        "scenario_id": scenario_id,
                        "expected": scenario["expected_outcome"],
                        "observed": run.get("status"),
                    }
                },
            )
        state.completed += 1

        if state.config.cleanup_policy == "AFTER_EACH_SCENARIO":
            self._cleanup_workload_objects(state, group_id, scenario_type)

    # -- preparing the backup under test -----------------------------------

    def _prepare_backup(
        self,
        state: RunState,
        scenario: dict[str, Any],
        application_id: str,
        group_id: str,
        scenario_type: str,
        severity: str,
        seed: int,
    ) -> str | None:
        group = state.groups.setdefault(
            group_id,
            GroupState(workload_seed=derive_seed(state.config.seed, group_id, "workload")),
        )
        profile = scenario["workload_profile"]
        scenario_id = scenario["scenario_id"]

        if scenario_type in FIXTURE_SCENARIO_TYPES:
            return self._prepare_fixture(
                state, scenario, application_id, group, profile, scenario_type, severity, seed
            )

        # A state fault needs a clean workload underneath it, so the group's
        # workload is regenerated from its own seed. Regeneration is
        # deterministic, so the lineage is identical every time.
        self._generate_group_workload(state, group, profile)

        if scenario_type == "UNUSUAL_BUT_HEALTHY":
            shape = workload_shape(profile, group.workload_seed)
            grown = faults.grow_workload_unusually(
                self.engine, self.storage, seed=seed, base_orders=shape["orders"]
            )
            state.bytes_generated += int(grown["summary"]["bytes_written"])
            self.client.update_scenario(scenario_id, notes=_note(grown))
        elif scenario_type == "MISSING_REFERENCED_OBJECT":
            injected = faults.inject_missing_referenced_object(
                self.engine, self.storage, severity=severity, seed=seed
            )
            self.client.update_scenario(scenario_id, notes=_note(injected.as_dict()))
        elif scenario_type == "INVALID_PDF":
            injected = faults.inject_invalid_pdf(
                self.engine, self.storage, severity=severity, seed=seed
            )
            self.client.update_scenario(scenario_id, notes=_note(injected.as_dict()))
        elif scenario_type == "SCHEMA_INCOMPATIBILITY":
            injected = faults.inject_schema_incompatibility(
                self.engine, severity=severity, seed=seed
            )
            self.client.update_scenario(scenario_id, notes=_note(injected.as_dict()))
        elif scenario_type == "HEALTHY":
            invariants = workload.verify_invariants(self.engine, self.storage)
            if not invariants["all_invoices_have_objects"]:
                # A HEALTHY scenario whose workload is already inconsistent
                # would contribute a mislabelled row, so it is abandoned.
                raise workload.WorkloadError(
                    "the generated workload is already inconsistent: "
                    f"{invariants['missing_count']} invoice(s) reference a missing "
                    "object. Refusing to label this backup healthy."
                )
        else:  # pragma: no cover - the plan only emits known types
            raise RunnerError(f"unsupported scenario type {scenario_type!r}")

        self.client.update_scenario(scenario_id, status="BACKING_UP")
        return self._capture_backup(application_id)

    def _generate_group_workload(
        self, state: RunState, group: GroupState, profile: str
    ) -> None:
        shape = workload_shape(profile, group.workload_seed)
        workload.reset_workload(self.engine, self.storage)
        summary = workload.generate_workload(
            self.engine,
            self.storage,
            customers=shape["customers"],
            orders=shape["orders"],
            invoice_min_kb=shape["invoice_min_kb"],
            invoice_max_kb=shape["invoice_max_kb"],
            seed=group.workload_seed,
        )
        state.bytes_generated += summary.bytes_written
        group.generated = True

    def _prepare_fixture(
        self,
        state: RunState,
        scenario: dict[str, Any],
        application_id: str,
        group: GroupState,
        profile: str,
        scenario_type: str,
        severity: str,
        seed: int,
    ) -> str | None:
        """Build the disposable fixture this scenario needs.

        The fixture is derived from a real capture, and the control plane
        builds it: this process has no backup repository credentials, so it
        could not read or write a package even if it tried.
        """
        scenario_id = scenario["scenario_id"]

        if group.baseline_backup_id is None:
            self._generate_group_workload(state, group, profile)
            self.client.update_scenario(scenario_id, status="BACKING_UP")
            group.baseline_backup_id = self._capture_backup(application_id)
            if group.baseline_backup_id is None:
                raise RunnerError("the baseline capture for this group did not complete")

        if scenario_type == "TEMPORAL_MISMATCH":
            if group.second_backup_id is None:
                # Advance the workload, then capture again. The two captures
                # are genuinely different points in time, which is what makes
                # recombining them a real inconsistency rather than a staged one.
                shape = workload_shape(profile, group.workload_seed)
                summary = workload.generate_workload(
                    self.engine,
                    self.storage,
                    customers=max(2, shape["customers"] // 5),
                    orders=max(5, shape["orders"] // 4),
                    invoice_min_kb=shape["invoice_min_kb"],
                    invoice_max_kb=shape["invoice_max_kb"],
                    seed=seed,
                    start_order_index=20_000,
                )
                state.bytes_generated += summary.bytes_written
                group.second_backup_id = self._capture_backup(application_id)
                if group.second_backup_id is None:
                    raise RunnerError("the second capture for this group did not complete")
            built = self.client.build_fixture(
                scenario_id,
                kind="TEMPORAL_MISMATCH",
                source_backup_id=group.second_backup_id,
                older_backup_id=group.baseline_backup_id,
                severity=severity,
                seed=seed,
            )
        else:
            built = self.client.build_fixture(
                scenario_id,
                kind=FIXTURE_KINDS[scenario_type],
                source_backup_id=group.baseline_backup_id,
                severity=severity,
                seed=seed,
            )
        state.bytes_generated += int(built.get("bytes_written") or 0)
        self.client.update_scenario(scenario_id, notes=_note(built))
        return built["backup_id"]

    def _capture_backup(self, application_id: str) -> str | None:
        """Take a backup with the real Phase 2 engine and wait for it."""
        accepted = self.client.request_backup(application_id)
        backup_id = accepted["backup_id"]
        backup = self.client.wait_for_backup(
            backup_id,
            timeout=self.settings.backup_timeout_seconds,
            poll=self.settings.backup_poll_seconds,
        )
        if backup.get("status") != "COMPLETED":
            raise RunnerError(
                f"backup {backup_id} finished as {backup.get('status')}: "
                f"{sanitize(str(backup.get('error_message') or 'no detail'))}"
            )
        return backup_id

    # -- failure and cleanup ------------------------------------------------

    def _fail_scenario(self, scenario_id: str, reason: str, message: str) -> None:
        cleaned = sanitize(message)
        logger.error(
            "Scenario failed",
            extra={"context": {"scenario_id": scenario_id, "reason": reason}},
        )
        try:
            self.client.update_scenario(
                scenario_id,
                status="FAILED",
                exclusion_reason=reason,
                error_message=cleaned,
            )
        except ControlPlaneError:
            logger.exception("Could not record the scenario failure")

    def _cleanup_workload_objects(
        self, state: RunState, group_id: str, scenario_type: str
    ) -> None:
        """Clear the research workload between scenarios.

        Only the research database and research bucket are touched, and only
        through the ownership-asserted helpers. A fixture's package is left
        alone here: it is removed by the run's fixture cleanup, which checks
        the research identifier prefix before deleting anything.
        """
        if scenario_type in FIXTURE_SCENARIO_TYPES:
            return
        try:
            workload.reset_workload(self.engine, self.storage)
            state.groups.pop(group_id, None)
        except (workload.WorkloadError, OwnershipError) as exc:
            logger.warning("Could not reset the research workload: %s", sanitize(str(exc)))

    def _cleanup_run(self, run_id: str) -> None:
        try:
            result = self.client.cleanup_fixtures(run_id)
            logger.info("Research fixtures cleaned up", extra={"context": result})
        except ControlPlaneError as exc:
            logger.warning("Could not clean up research fixtures: %s", sanitize(str(exc)))
        try:
            workload.reset_workload(self.engine, self.storage)
        except (workload.WorkloadError, OwnershipError) as exc:
            logger.warning("Could not reset the research workload: %s", sanitize(str(exc)))


def _note(payload: dict[str, Any]) -> str:
    import json

    return sanitize(json.dumps(payload, sort_keys=True, default=str), limit=4000)


__all__ = [
    "FIXTURE_KINDS",
    "HEALTHY_TYPES",
    "STATE_FAULT_TYPES",
    "BudgetExceeded",
    "GroupState",
    "ResearchRunner",
    "RunState",
    "RunnerError",
]
