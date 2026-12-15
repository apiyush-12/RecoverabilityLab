"""Research scenario configuration: validation and deterministic planning.

Shared by the control plane (which validates what an API caller submits) and
the research runner (which executes it), for the same reason the manifest
schema is shared: a configuration one side accepts and the other interprets
differently is a silent source of unreproducible datasets.

Reproducibility is the whole point of this module. Given a configuration and
a seed, :func:`plan_scenarios` returns exactly the same ordered plan on every
machine and every Python version -- the shuffle uses ``random.Random`` seeded
explicitly, and per-scenario seeds come from a SHA-256 of the identifying
tuple rather than from ``hash()``, whose values are randomised per process.

Stdlib only, so both services can import it without agreeing on dependencies.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import asdict, dataclass
from typing import Any

CONFIG_VERSION = 1

WORKLOAD_PROFILES = ("SMALL", "MEDIUM", "LARGE")

SCENARIO_TYPES = (
    "HEALTHY",
    "MISSING_REFERENCED_OBJECT",
    "CORRUPTED_BACKUP_ARTIFACT",
    "TEMPORAL_MISMATCH",
    "SCHEMA_INCOMPATIBILITY",
    "INVALID_PDF",
    "VERIFICATION_INFRASTRUCTURE_ERROR",
    "UNUSUAL_BUT_HEALTHY",
)

FAULT_SEVERITIES = ("NONE", "LOW", "MEDIUM", "HIGH")

# Workload sizes. Deliberately modest: these are initial configurable
# defaults for a laptop-scale lab, not a claim about production scale.
PROFILE_RANGES: dict[str, dict[str, tuple[int, int]]] = {
    "SMALL": {"customers": (10, 10), "orders": (20, 50), "invoice_kb": (3, 12)},
    "MEDIUM": {"customers": (25, 50), "orders": (100, 200), "invoice_kb": (3, 25)},
    "LARGE": {"customers": (50, 100), "orders": (300, 500), "invoice_kb": (3, 40)},
}

# Scenarios whose fault lives in the backup package rather than in the
# application state. These build a disposable fixture from a real backup
# instead of capturing a fresh one.
FIXTURE_SCENARIO_TYPES = (
    "CORRUPTED_BACKUP_ARTIFACT",
    "TEMPORAL_MISMATCH",
    "VERIFICATION_INFRASTRUCTURE_ERROR",
)

# TEMPORAL_MISMATCH recombines two points in time, so its group needs two
# captures rather than one.
MULTI_CAPTURE_SCENARIO_TYPES = ("TEMPORAL_MISMATCH",)

DEFAULT_SEVERITY: dict[str, str] = {
    "HEALTHY": "NONE",
    "UNUSUAL_BUT_HEALTHY": "NONE",
    "MISSING_REFERENCED_OBJECT": "MEDIUM",
    "CORRUPTED_BACKUP_ARTIFACT": "HIGH",
    "TEMPORAL_MISMATCH": "MEDIUM",
    "SCHEMA_INCOMPATIBILITY": "HIGH",
    "INVALID_PDF": "LOW",
    "VERIFICATION_INFRASTRUCTURE_ERROR": "NONE",
}

CLEANUP_POLICIES = ("AFTER_EACH_SCENARIO", "AFTER_RUN", "NEVER")

# Hard ceilings. A configuration may ask for less; it may not ask for more.
ABSOLUTE_MAX_SCENARIOS = 5000
ABSOLUTE_MAX_STORAGE_MB = 102400
ABSOLUTE_MAX_DURATION_MINUTES = 10080


class ConfigError(ValueError):
    """Raised when a research configuration is not usable."""


@dataclass(frozen=True)
class Limits:
    max_scenarios: int = 200
    max_storage_mb: int = 4096
    max_duration_minutes: int = 480
    scenario_timeout_seconds: int = 2400


@dataclass(frozen=True)
class ResearchConfig:
    name: str
    seed: int
    scenario_count: int
    workload_group_count: int
    workload_profiles: tuple[str, ...]
    scenario_distribution: dict[str, int]
    fault_severity: dict[str, str]
    max_concurrent_scenarios: int
    cleanup_policy: str
    limits: Limits
    config_version: int = CONFIG_VERSION

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["workload_profiles"] = list(self.workload_profiles)
        return payload

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)


@dataclass(frozen=True)
class PlannedScenario:
    sequence: int
    workload_group_id: str
    workload_profile: str
    scenario_type: str
    fault_severity: str
    generation_seed: int
    # True when this scenario needs its own freshly generated workload.
    # The first scenario in each group regenerates; later ones reuse it, so
    # the group really is one lineage rather than several.
    regenerate_workload: bool
    captures_required: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ConfigError(message)


def _positive_int(payload: dict[str, Any], key: str, default: int | None = None) -> int:
    value = payload.get(key, default)
    _require(value is not None, f"'{key}' is required")
    _require(
        isinstance(value, int) and not isinstance(value, bool) and value > 0,
        f"'{key}' must be a positive integer, got {value!r}",
    )
    return int(value)


def parse_config(payload: dict[str, Any], *, hard_limits: dict[str, int] | None = None) -> ResearchConfig:
    """Validate a configuration document and fill in documented defaults.

    ``hard_limits`` lets the deployment impose a ceiling the configuration
    cannot exceed, which is how the API refuses an oversized run rather than
    warning about it.
    """
    _require(isinstance(payload, dict), "configuration must be a JSON object")

    version = payload.get("config_version", CONFIG_VERSION)
    _require(
        version == CONFIG_VERSION,
        f"unsupported config_version {version!r}; expected {CONFIG_VERSION}",
    )

    name = payload.get("name")
    _require(
        isinstance(name, str) and 1 <= len(name) <= 100,
        "'name' must be a string of 1 to 100 characters",
    )

    seed = payload.get("seed", 42)
    _require(
        isinstance(seed, int) and not isinstance(seed, bool) and 0 <= seed < 2**31,
        "'seed' must be an integer between 0 and 2^31",
    )

    profiles_raw = payload.get("workload_profiles") or list(WORKLOAD_PROFILES)
    _require(
        isinstance(profiles_raw, list) and profiles_raw,
        "'workload_profiles' must be a non-empty list",
    )
    unknown = [item for item in profiles_raw if item not in WORKLOAD_PROFILES]
    _require(not unknown, f"unknown workload profile(s): {unknown}")
    # Deduplicate while keeping the caller's order, so the plan is stable.
    profiles: tuple[str, ...] = tuple(dict.fromkeys(profiles_raw))

    distribution_raw = payload.get("scenario_distribution")
    if distribution_raw is None:
        types = payload.get("scenario_types") or list(SCENARIO_TYPES)
        _require(isinstance(types, list) and types, "'scenario_types' must be a non-empty list")
        unknown = [item for item in types if item not in SCENARIO_TYPES]
        _require(not unknown, f"unknown scenario type(s): {unknown}")
        distribution = {scenario_type: 1 for scenario_type in dict.fromkeys(types)}
    else:
        _require(
            isinstance(distribution_raw, dict) and distribution_raw,
            "'scenario_distribution' must be a non-empty object",
        )
        unknown = [key for key in distribution_raw if key not in SCENARIO_TYPES]
        _require(not unknown, f"unknown scenario type(s): {unknown}")
        for key, weight in distribution_raw.items():
            _require(
                isinstance(weight, int) and not isinstance(weight, bool) and weight >= 0,
                f"weight for '{key}' must be a non-negative integer",
            )
        distribution = {key: int(value) for key, value in distribution_raw.items()}
        _require(sum(distribution.values()) > 0, "'scenario_distribution' weights sum to zero")

    severity = dict(DEFAULT_SEVERITY)
    severity_raw = payload.get("fault_severity") or {}
    _require(isinstance(severity_raw, dict), "'fault_severity' must be an object")
    for key, value in severity_raw.items():
        _require(key in SCENARIO_TYPES, f"unknown scenario type in fault_severity: {key}")
        _require(value in FAULT_SEVERITIES, f"unknown fault severity {value!r} for {key}")
        severity[key] = value

    scenario_count = _positive_int(payload, "scenario_count")
    group_count = payload.get("workload_group_count")
    if group_count is None:
        # One group per three scenarios by default, which keeps related
        # variants together without collapsing the dataset into a handful of
        # lineages.
        group_count = max(1, scenario_count // 3)
    _require(
        isinstance(group_count, int) and not isinstance(group_count, bool) and group_count > 0,
        "'workload_group_count' must be a positive integer",
    )
    _require(
        group_count <= scenario_count,
        "'workload_group_count' cannot exceed 'scenario_count'",
    )

    concurrency = payload.get("max_concurrent_scenarios", 1)
    _require(
        concurrency == 1,
        "'max_concurrent_scenarios' must be 1: the recovery environment serves "
        "one verification at a time, so concurrent scenarios could not be "
        "attributed to individual backups",
    )

    cleanup = payload.get("cleanup_policy", "AFTER_EACH_SCENARIO")
    _require(cleanup in CLEANUP_POLICIES, f"'cleanup_policy' must be one of {CLEANUP_POLICIES}")

    limits_raw = payload.get("limits") or {}
    _require(isinstance(limits_raw, dict), "'limits' must be an object")
    limits = Limits(
        max_scenarios=_positive_int(limits_raw, "max_scenarios", Limits.max_scenarios),
        max_storage_mb=_positive_int(limits_raw, "max_storage_mb", Limits.max_storage_mb),
        max_duration_minutes=_positive_int(
            limits_raw, "max_duration_minutes", Limits.max_duration_minutes
        ),
        scenario_timeout_seconds=_positive_int(
            limits_raw, "scenario_timeout_seconds", Limits.scenario_timeout_seconds
        ),
    )
    _require(
        limits.max_scenarios <= ABSOLUTE_MAX_SCENARIOS,
        f"'limits.max_scenarios' may not exceed {ABSOLUTE_MAX_SCENARIOS}",
    )
    _require(
        limits.max_storage_mb <= ABSOLUTE_MAX_STORAGE_MB,
        f"'limits.max_storage_mb' may not exceed {ABSOLUTE_MAX_STORAGE_MB}",
    )
    _require(
        limits.max_duration_minutes <= ABSOLUTE_MAX_DURATION_MINUTES,
        f"'limits.max_duration_minutes' may not exceed {ABSOLUTE_MAX_DURATION_MINUTES}",
    )
    _require(
        scenario_count <= limits.max_scenarios,
        f"'scenario_count' ({scenario_count}) exceeds 'limits.max_scenarios' "
        f"({limits.max_scenarios})",
    )

    for key, ceiling in (hard_limits or {}).items():
        actual = {
            "max_scenarios": scenario_count,
            "max_storage_mb": limits.max_storage_mb,
            "max_duration_minutes": limits.max_duration_minutes,
        }.get(key)
        if actual is not None:
            _require(
                actual <= ceiling,
                f"{key} of {actual} exceeds this deployment's ceiling of {ceiling}",
            )

    return ResearchConfig(
        name=name,
        seed=seed,
        scenario_count=scenario_count,
        workload_group_count=int(group_count),
        workload_profiles=profiles,
        scenario_distribution=distribution,
        fault_severity=severity,
        max_concurrent_scenarios=1,
        cleanup_policy=cleanup,
        limits=limits,
    )


def derive_seed(*parts: Any) -> int:
    """A stable 31-bit seed from identifying parts.

    SHA-256 rather than ``hash()``: Python randomises string hashing per
    process, so a plan built with ``hash()`` would differ between runs of the
    same configuration and quietly destroy reproducibility.
    """
    digest = hashlib.sha256("|".join(str(part) for part in parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def expand_distribution(distribution: dict[str, int], count: int) -> list[str]:
    """Expand weights into exactly ``count`` scenario types.

    Largest-remainder allocation, with a deterministic tie-break on the type
    name, so the same weights always produce the same multiset.
    """
    total_weight = sum(distribution.values())
    if total_weight <= 0:
        raise ConfigError("scenario distribution weights sum to zero")

    ordered = sorted(distribution.items())
    exact = {name: count * weight / total_weight for name, weight in ordered}
    allocated = {name: int(value) for name, value in exact.items()}
    remaining = count - sum(allocated.values())
    if remaining > 0:
        by_remainder = sorted(
            ordered, key=lambda item: (-(exact[item[0]] - allocated[item[0]]), item[0])
        )
        for index in range(remaining):
            allocated[by_remainder[index % len(by_remainder)][0]] += 1

    expanded: list[str] = []
    for name, number in sorted(allocated.items()):
        expanded.extend([name] * number)
    return expanded


def plan_scenarios(config: ResearchConfig) -> list[PlannedScenario]:
    """Produce the ordered, reproducible scenario plan.

    Scenarios are grouped by workload lineage, and the grouping is what the
    dataset splitter later relies on: variants derived from one generated
    workload share a ``workload_group_id`` and therefore always land in the
    same split.
    """
    types = expand_distribution(config.scenario_distribution, config.scenario_count)
    rng = random.Random(config.seed)
    rng.shuffle(types)

    group_count = min(config.workload_group_count, config.scenario_count)
    buckets: list[list[str]] = [[] for _ in range(group_count)]
    for index, scenario_type in enumerate(types):
        buckets[index % group_count].append(scenario_type)

    planned: list[PlannedScenario] = []
    sequence = 0
    for group_index, bucket in enumerate(buckets):
        group_id = f"WG-{config.seed:08d}-{group_index:04d}"
        profile = config.workload_profiles[
            derive_seed(config.seed, "profile", group_index) % len(config.workload_profiles)
        ]
        # Order within a group is deterministic and puts the healthy baseline
        # first where one exists, so a group's fixtures are always built from
        # a capture that already succeeded.
        bucket.sort(key=lambda name: (name not in ("HEALTHY", "UNUSUAL_BUT_HEALTHY"), name))
        for position, scenario_type in enumerate(bucket):
            planned.append(
                PlannedScenario(
                    sequence=sequence,
                    workload_group_id=group_id,
                    workload_profile=profile,
                    scenario_type=scenario_type,
                    fault_severity=config.fault_severity.get(scenario_type, "NONE"),
                    generation_seed=derive_seed(
                        config.seed, group_id, scenario_type, position
                    ),
                    regenerate_workload=position == 0,
                    captures_required=(
                        2 if scenario_type in MULTI_CAPTURE_SCENARIO_TYPES else 1
                    ),
                )
            )
            sequence += 1
    return planned


def workload_shape(profile: str, seed: int) -> dict[str, int]:
    """Concrete, reproducible workload size for a profile.

    The ranges are configuration defaults rather than production figures,
    and the chosen values are recorded on the scenario so a run can be
    reproduced exactly.
    """
    ranges = PROFILE_RANGES.get(profile)
    if ranges is None:
        raise ConfigError(f"unknown workload profile {profile!r}")
    rng = random.Random(seed)
    customers = rng.randint(*ranges["customers"])
    orders = rng.randint(*ranges["orders"])
    return {
        "customers": customers,
        "orders": orders,
        "invoices": orders,
        "invoice_min_kb": ranges["invoice_kb"][0],
        "invoice_max_kb": ranges["invoice_kb"][1],
    }


def estimate_storage_mb(plan: list[PlannedScenario]) -> float:
    """A rough storage estimate, clearly labelled as an estimate.

    Based on the midpoint of each profile's configured ranges, not on any
    measurement. Real usage is recorded on the run once something has
    actually been written.
    """
    total_kb = 0.0
    for scenario in plan:
        shape = workload_shape(scenario.workload_profile, scenario.generation_seed)
        average_kb = (shape["invoice_min_kb"] + shape["invoice_max_kb"]) / 2
        objects_kb = shape["invoices"] * average_kb
        # A package holds the objects plus an archive; the archive compresses
        # well, so a quarter of the object bytes is a reasonable rough share.
        package_kb = objects_kb * 1.25
        # Source workload plus the stored package, times the captures needed.
        total_kb += (objects_kb + package_kb) * scenario.captures_required
    return round(total_kb / 1024, 2)


__all__ = [
    "ABSOLUTE_MAX_DURATION_MINUTES",
    "ABSOLUTE_MAX_SCENARIOS",
    "ABSOLUTE_MAX_STORAGE_MB",
    "CLEANUP_POLICIES",
    "CONFIG_VERSION",
    "DEFAULT_SEVERITY",
    "FAULT_SEVERITIES",
    "FIXTURE_SCENARIO_TYPES",
    "MULTI_CAPTURE_SCENARIO_TYPES",
    "PROFILE_RANGES",
    "SCENARIO_TYPES",
    "WORKLOAD_PROFILES",
    "ConfigError",
    "Limits",
    "PlannedScenario",
    "ResearchConfig",
    "derive_seed",
    "estimate_storage_mb",
    "expand_distribution",
    "parse_config",
    "plan_scenarios",
    "workload_shape",
]
