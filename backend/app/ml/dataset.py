"""Loading and validating a Phase 4 dataset export.

Nothing here creates data. If a dataset is missing, incomplete, built
under a different feature schema, or too small to support a defensible
procedure, this module raises with the reason. A training run that quietly
substituted something else for a missing dataset would produce a model
whose provenance nobody could reconstruct.
"""
from __future__ import annotations

import csv
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.ml.config import training_limits
from app.models import DatasetVersion
from app.models.enums import (
    SPLIT_HOLDOUT,
    SPLIT_TEST,
    SPLIT_TRAIN,
    SPLIT_VALIDATION,
)
from app.research.leakage import ALLOWED_TRACE_COLUMNS, check_split_groups
from app.research.schema import (
    FEATURE_SCHEMA_VERSION,
    FORBIDDEN_FEATURE_COLUMNS,
    FORBIDDEN_FEATURE_SUBSTRINGS,
    IDENTIFIER_COLUMNS,
    TARGET_COLUMN,
    deterministic_names,
    policy_names,
    predictor_names,
    spec_for,
)

logger = logging.getLogger("control_plane.ml.dataset")

# Files a training run reads. features.csv and outcomes.csv are mandatory;
# the rest enrich the run and their absence is reported, not guessed at.
REQUIRED_FILES = ("features.csv", "outcomes.csv", "provenance.jsonl")
OPTIONAL_FILES = (
    "split_manifest.json",
    "schema.json",
    "dataset_report.json",
    "deterministic_rules.csv",
    "train.csv",
    "validation.csv",
    "test.csv",
    "holdout.csv",
)

SPLIT_FILES = {
    SPLIT_TRAIN: "train.csv",
    SPLIT_VALIDATION: "validation.csv",
    SPLIT_TEST: "test.csv",
    SPLIT_HOLDOUT: "holdout.csv",
}


class DatasetError(RuntimeError):
    """Raised when a dataset cannot be used for training."""


@dataclass
class DatasetSplit:
    name: str
    sample_ids: list[str] = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.sample_ids)


@dataclass
class LoadedDataset:
    """One versioned dataset, loaded and cross-checked.

    Rows are kept as plain dictionaries keyed by ``sample_id`` so this
    module stays usable without pandas. The training module builds frames
    from them.
    """

    dataset_version: str
    directory: Path
    feature_schema_version: str
    features: dict[str, dict[str, Any]]
    labels: dict[str, int]
    groups: dict[str, str]
    provenance: dict[str, dict[str, Any]]
    rules: dict[str, dict[str, Any]] = field(default_factory=dict)
    splits: dict[str, DatasetSplit] = field(default_factory=dict)
    split_manifest: dict[str, Any] = field(default_factory=dict)
    quality_report: dict[str, Any] = field(default_factory=dict)
    checksum: str | None = None
    warnings: list[str] = field(default_factory=list)
    # True only when every row came from an executed backup and an executed
    # recovery verification. Fixture datasets set this False and the models
    # they produce can never be activated.
    is_research_data: bool = True

    @property
    def sample_ids(self) -> list[str]:
        return list(self.features)

    @property
    def row_count(self) -> int:
        return len(self.features)

    @property
    def group_count(self) -> int:
        return len(set(self.groups.values()))

    def split_ids(self, name: str) -> list[str]:
        split = self.splits.get(name)
        return list(split.sample_ids) if split else []

    def label_counts(self, sample_ids: list[str] | None = None) -> dict[int, int]:
        ids = sample_ids if sample_ids is not None else self.sample_ids
        counts = {0: 0, 1: 0}
        for sample_id in ids:
            label = self.labels.get(sample_id)
            if label in counts:
                counts[label] += 1
        return counts

    def summary(self) -> dict[str, Any]:
        return {
            "dataset_version": self.dataset_version,
            "feature_schema_version": self.feature_schema_version,
            "rows": self.row_count,
            "workload_groups": self.group_count,
            "class_distribution": {
                "recoverable_label_0": self.label_counts()[0],
                "unrecoverable_label_1": self.label_counts()[1],
            },
            "splits": {name: split.size for name, split in self.splits.items()},
            "is_research_data": self.is_research_data,
            "warnings": list(self.warnings),
        }


# ---------------------------------------------------------------------------
# Reading the files
# ---------------------------------------------------------------------------


def _read_csv(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _coerce(value: Any, name: str) -> Any:
    """Turn a CSV string into a typed value using the feature schema.

    An empty cell becomes ``None``, never 0 and never "". The distinction
    between "no previous backup existed" and "the change was zero percent"
    is one this dataset is built to preserve.
    """
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped == "":
            return None
        value = stripped

    spec = spec_for(name)
    kind = spec.kind if spec else "categorical"
    if kind == "numeric":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise DatasetError(
                f"feature '{name}' has non-numeric value {value!r}"
            ) from exc
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        lowered = str(value).lower()
        if lowered in ("true", "1"):
            return True
        if lowered in ("false", "0"):
            return False
        raise DatasetError(f"feature '{name}' has non-boolean value {value!r}")
    return str(value)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def dataset_directory(session: Session, dataset_version: str) -> Path:
    """Resolve an exported dataset's directory from its registry record."""
    record = session.get(DatasetVersion, f"DS-{dataset_version}")
    if record is None:
        raise DatasetError(
            f"dataset version '{dataset_version}' is not registered. Generate and "
            "export a research dataset before training."
        )
    root = Path(get_settings().research_data_dir)
    directory = root / record.export_location
    if not directory.is_dir():
        raise DatasetError(
            f"dataset version '{dataset_version}' is registered but its files are "
            f"missing from {directory}"
        )
    return directory


def load_dataset(
    session: Session,
    dataset_version: str,
    *,
    include_policy_features: bool = False,
) -> LoadedDataset:
    """Load a registered dataset version and validate it for training."""
    directory = dataset_directory(session, dataset_version)
    record = session.get(DatasetVersion, f"DS-{dataset_version}")
    loaded = load_from_directory(
        directory,
        dataset_version=dataset_version,
        include_policy_features=include_policy_features,
    )
    if record is not None:
        loaded.checksum = record.checksum
        if record.quality_status == "UNUSABLE":
            loaded.warnings.append(
                "the dataset quality report marks this version UNUSABLE; training "
                "on it is unlikely to produce a defensible model"
            )
    return loaded


def load_from_directory(
    directory: Path,
    *,
    dataset_version: str | None = None,
    include_policy_features: bool = False,
    is_research_data: bool = True,
) -> LoadedDataset:
    """Load a dataset from an export directory.

    Used directly by unit tests against fixture exports. Fixture callers
    pass ``is_research_data=False``, which propagates to the trained
    model's origin and blocks activation.
    """
    directory = Path(directory)
    if not directory.is_dir():
        raise DatasetError(f"no dataset directory at {directory}")

    missing = [name for name in REQUIRED_FILES if not (directory / name).is_file()]
    if missing:
        raise DatasetError(
            f"dataset at {directory} is incomplete; missing {missing}. A dataset "
            "must be exported by the Phase 4 pipeline before it can be used."
        )

    feature_rows = _read_csv(directory / "features.csv")
    outcome_rows = _read_csv(directory / "outcomes.csv")
    provenance_rows = _read_jsonl(directory / "provenance.jsonl")
    if not feature_rows:
        raise DatasetError(f"dataset at {directory} contains no feature rows")

    schema_version = FEATURE_SCHEMA_VERSION
    schema_path = directory / "schema.json"
    if schema_path.is_file():
        document = _read_json(schema_path)
        schema_version = str(
            document.get("feature_schema_version") or FEATURE_SCHEMA_VERSION
        )

    selected = predictor_names() + (policy_names() if include_policy_features else [])
    present = set(feature_rows[0])
    missing_features = [name for name in selected if name not in present]
    if missing_features:
        raise DatasetError(
            f"dataset is missing required predictor column(s) {missing_features}. "
            f"It was exported under feature schema {schema_version}; this build "
            f"expects {FEATURE_SCHEMA_VERSION}."
        )

    features: dict[str, dict[str, Any]] = {}
    for row in feature_rows:
        sample_id = row.get("sample_id")
        if not sample_id:
            raise DatasetError("a feature row has no sample_id")
        if sample_id in features:
            raise DatasetError(f"duplicate sample_id {sample_id!r} in features.csv")
        features[sample_id] = {name: _coerce(row.get(name), name) for name in selected}

    labels: dict[str, int] = {}
    for row in outcome_rows:
        sample_id = row.get("sample_id")
        if sample_id is None:
            continue
        raw = row.get(TARGET_COLUMN)
        if raw is None or str(raw).strip() == "":
            raise DatasetError(f"sample {sample_id} has no {TARGET_COLUMN} value")
        try:
            label = int(float(str(raw)))
        except ValueError as exc:
            raise DatasetError(
                f"sample {sample_id} has non-numeric {TARGET_COLUMN} {raw!r}"
            ) from exc
        if label not in (0, 1):
            raise DatasetError(
                f"sample {sample_id} has {TARGET_COLUMN}={label}; this is a binary "
                "task and only 0 and 1 are valid"
            )
        labels[sample_id] = label

    unlabelled = sorted(set(features) - set(labels))
    if unlabelled:
        raise DatasetError(
            f"{len(unlabelled)} feature row(s) have no outcome row, for example "
            f"{unlabelled[:3]}"
        )

    groups: dict[str, str] = {}
    provenance: dict[str, dict[str, Any]] = {}
    for row in provenance_rows:
        sample_id = row.get("sample_id")
        if not sample_id:
            continue
        provenance[sample_id] = row
        group = row.get("workload_group_id")
        # A row with no recorded group is treated as its own group: unknown
        # relatedness is read as unrelated, which is the conservative
        # reading for splitting.
        groups[sample_id] = str(group) if group else f"ungrouped:{sample_id}"
    for sample_id in features:
        groups.setdefault(sample_id, f"ungrouped:{sample_id}")

    rules: dict[str, dict[str, Any]] = {}
    rules_path = directory / "deterministic_rules.csv"
    if rules_path.is_file():
        for row in _read_csv(rules_path):
            sample_id = row.get("sample_id")
            if sample_id:
                rules[sample_id] = {
                    name: str(row.get(name, "")).lower() == "true"
                    for name in deterministic_names()
                }

    splits: dict[str, DatasetSplit] = {}
    for name, filename in SPLIT_FILES.items():
        path = directory / filename
        if not path.is_file():
            continue
        ids = [row["sample_id"] for row in _read_csv(path) if row.get("sample_id")]
        splits[name] = DatasetSplit(name=name, sample_ids=ids)

    split_manifest: dict[str, Any] = {}
    manifest_path = directory / "split_manifest.json"
    if manifest_path.is_file():
        split_manifest = _read_json(manifest_path)

    quality_report: dict[str, Any] = {}
    report_path = directory / "dataset_report.json"
    if report_path.is_file():
        quality_report = _read_json(report_path)

    dataset = LoadedDataset(
        dataset_version=dataset_version or directory.name,
        directory=directory,
        feature_schema_version=schema_version,
        features=features,
        labels=labels,
        groups=groups,
        provenance=provenance,
        rules=rules,
        splits=splits,
        split_manifest=split_manifest,
        quality_report=quality_report,
        is_research_data=is_research_data,
    )
    logger.info(
        "Dataset loaded",
        extra={
            "context": {
                "dataset_version": dataset.dataset_version,
                "rows": dataset.row_count,
                "groups": dataset.group_count,
                "research_data": is_research_data,
            }
        },
    )
    return dataset


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _is_forbidden(column: str) -> bool:
    if column in ALLOWED_TRACE_COLUMNS:
        return False
    if column in FORBIDDEN_FEATURE_COLUMNS or column in IDENTIFIER_COLUMNS:
        return True
    lowered = column.lower()
    return any(token in lowered for token in FORBIDDEN_FEATURE_SUBSTRINGS)


def assert_feature_columns_clean(columns: list[str]) -> None:
    """Refuse a feature matrix that carries outcome or identifier columns.

    This repeats the Phase 4 export check at training time on purpose. The
    export gate protects the files; this one protects the model, and a
    hand-assembled or hand-edited dataset reaches the model without passing
    the export again.
    """
    offending = sorted({column for column in columns if _is_forbidden(column)})
    if offending:
        raise DatasetError(
            f"refusing to train on column(s) {offending}: they carry the outcome or "
            "identify the sample, so a model using them would learn nothing "
            "transferable"
        )


def validate_for_training(
    dataset: LoadedDataset, *, include_policy_features: bool = False
) -> list[str]:
    """Check a dataset can support a defensible training procedure.

    Returns non-fatal warnings. Fatal problems raise ``DatasetError``,
    because the alternative is a model nobody should trust that looks
    exactly like one they should.
    """
    warnings = list(dataset.warnings)
    limits = training_limits()

    if dataset.feature_schema_version != FEATURE_SCHEMA_VERSION:
        raise DatasetError(
            f"dataset was exported under feature schema "
            f"{dataset.feature_schema_version} but this build implements "
            f"{FEATURE_SCHEMA_VERSION}. Re-export the dataset or check out the "
            "matching build; reinterpreting old features under a new definition "
            "would silently change what the model was trained on."
        )

    selected = predictor_names() + (policy_names() if include_policy_features else [])
    assert_feature_columns_clean(selected)

    # Splits. Without a train split there is nothing to fit; without
    # validation there is nothing to select or calibrate on.
    train_ids = dataset.split_ids(SPLIT_TRAIN)
    validation_ids = dataset.split_ids(SPLIT_VALIDATION)
    test_ids = dataset.split_ids(SPLIT_TEST)
    if not train_ids:
        raise DatasetError(
            "the dataset has no training split. Export it with the Phase 4 "
            "pipeline, which writes train.csv, validation.csv and test.csv."
        )
    if not validation_ids:
        raise DatasetError(
            "the dataset has no validation split. Model selection and probability "
            "calibration both need data that is neither the training set nor the "
            "held-out test set."
        )
    if not test_ids:
        warnings.append(
            "the dataset has no test split; held-out evaluation will be skipped "
            "and the model's reported performance will rest on validation data only"
        )

    unknown = [
        sample_id
        for ids in (train_ids, validation_ids, test_ids)
        for sample_id in ids
        if sample_id not in dataset.features
    ]
    if unknown:
        raise DatasetError(
            f"{len(unknown)} sample(s) appear in a split file but not in "
            f"features.csv, for example {unknown[:3]}"
        )

    # Group isolation. This is the check that decides whether a reported
    # score means anything at all.
    group_members = {
        name: sorted({dataset.groups[sample_id] for sample_id in dataset.split_ids(name)})
        for name in (SPLIT_TRAIN, SPLIT_VALIDATION, SPLIT_TEST, SPLIT_HOLDOUT)
        if dataset.split_ids(name)
    }
    overlap = check_split_groups(group_members)
    if overlap:
        raise DatasetError(
            "workload group(s) appear in more than one split: "
            f"{[entry['group'] for entry in overlap][:5]}. A model evaluated across "
            "a shared workload lineage is scored partly on data it trained on."
        )

    overlapping_ids = set(train_ids) & (set(validation_ids) | set(test_ids))
    if overlapping_ids:
        raise DatasetError(
            f"{len(overlapping_ids)} sample(s) appear in both the training split "
            "and an evaluation split"
        )

    # Size and class balance.
    if len(train_ids) < limits["min_training_rows"]:
        raise DatasetError(
            f"the training split has {len(train_ids)} row(s); at least "
            f"{limits['min_training_rows']} are required. Generate a larger "
            "research run before training."
        )
    train_groups = {dataset.groups[sample_id] for sample_id in train_ids}
    if len(train_groups) < limits["min_training_groups"]:
        raise DatasetError(
            f"the training split spans {len(train_groups)} workload group(s); at "
            f"least {limits['min_training_groups']} are required. Row count is not "
            "the binding constraint here: rows from one workload lineage are not "
            "independent observations."
        )

    train_counts = dataset.label_counts(train_ids)
    if train_counts[0] == 0 or train_counts[1] == 0:
        raise DatasetError(
            f"the training split contains only one class "
            f"(recoverable={train_counts[0]}, unrecoverable={train_counts[1]}). "
            "A classifier cannot be fitted, and a model that always predicts the "
            "majority class is not a prediction."
        )
    if train_counts[1] < limits["min_positive_rows"]:
        raise DatasetError(
            f"the training split has {train_counts[1]} confirmed restore "
            f"failure(s); at least {limits['min_positive_rows']} are required to "
            "fit anything meaningful about the minority class."
        )

    validation_counts = dataset.label_counts(validation_ids)
    if validation_counts[0] == 0 or validation_counts[1] == 0:
        raise DatasetError(
            f"the validation split contains only one class "
            f"(recoverable={validation_counts[0]}, "
            f"unrecoverable={validation_counts[1]}). Ranking and calibration "
            "metrics are undefined on a single-class set, so no model could be "
            "selected on evidence."
        )

    if test_ids:
        test_counts = dataset.label_counts(test_ids)
        if test_counts[0] == 0 or test_counts[1] == 0:
            warnings.append(
                "the test split contains only one class; ranking and calibration "
                "metrics will be reported as unavailable rather than computed"
            )

    # Advisory observations.
    positives = dataset.label_counts()[1]
    ratio = positives / dataset.row_count if dataset.row_count else 0.0
    if ratio < 0.05 or ratio > 0.95:
        warnings.append(
            f"the class balance is {ratio:.1%} unrecoverable; metrics on a set this "
            "skewed are fragile and should be read with the confusion matrix beside "
            "them"
        )
    if dataset.group_count < 10:
        warnings.append(
            f"the dataset spans {dataset.group_count} workload group(s); with so few "
            "independent lineages, a difference between two models may not be real"
        )
    if not dataset.rules:
        warnings.append(
            "deterministic_rules.csv is absent, so the cheap pre-restore rule "
            "baseline cannot be computed and model gains cannot be compared "
            "against it"
        )

    return warnings


__all__ = [
    "DatasetError",
    "DatasetSplit",
    "LoadedDataset",
    "assert_feature_columns_clean",
    "dataset_directory",
    "load_dataset",
    "load_from_directory",
    "validate_for_training",
]
