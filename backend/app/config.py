"""Control plane configuration and the server-side connection registry.

Security model for Phase 1
--------------------------
Credentials for the resources RecoverabilityLab may reach are defined *only*
in server-side environment configuration and exposed internally as named
"connection references" (for example ``demo_postgres`` and ``demo_s3``).

The API accepts those reference names, never raw connection URLs. This keeps
plaintext credentials out of the control plane database, out of API responses
and out of the browser, and it prevents the connection-test endpoint from
being used to reach arbitrary network destinations.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class DatabaseConnection:
    """A named, server-side configured PostgreSQL connection."""

    ref: str
    label: str
    host: str
    port: int
    database: str
    username: str
    password: str

    @property
    def sqlalchemy_url(self) -> str:
        return (
            f"postgresql+psycopg2://{self.username}:{self.password}"
            f"@{self.host}:{self.port}/{self.database}"
        )

    def public_summary(self) -> dict[str, object]:
        """Non-secret description safe to return through the API."""
        return {
            "ref": self.ref,
            "label": self.label,
            "host": self.host,
            "port": self.port,
            "database": self.database,
            "username": self.username,
        }


@dataclass(frozen=True)
class StorageConnection:
    """A named, server-side configured S3-compatible storage connection."""

    ref: str
    label: str
    endpoint_url: str
    region: str
    access_key: str
    secret_key: str
    default_bucket: str

    def public_summary(self) -> dict[str, object]:
        return {
            "ref": self.ref,
            "label": self.label,
            "endpoint_url": self.endpoint_url,
            "region": self.region,
            "default_bucket": self.default_bucket,
        }


class ControlPlaneSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    app_name: str = "RecoverabilityLab Control Plane"
    version: str = "0.1.0"
    log_level: str = "INFO"

    control_plane_database_url: str = "sqlite:////var/lib/recoverabilitylab/control_plane.db"
    cors_allow_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Demo PostgreSQL connection (reference name: demo_postgres)
    demo_postgres_host: str = "postgres"
    demo_postgres_port: int = 5432
    demo_postgres_db: str = "invoicedb"
    demo_postgres_user: str = "invoice_app"
    demo_postgres_password: str = "change_me"

    # Demo object storage connection (reference name: demo_s3)
    demo_s3_endpoint_url: str = "http://seaweedfs:8333"
    demo_s3_region: str = "us-east-1"
    demo_s3_access_key: str = "devaccesskey"
    demo_s3_secret_key: str = "devsecretkey123"
    demo_s3_bucket: str = "company-invoices"

    # Demo application service
    demo_app_base_url: str = "http://demo_app:8001"
    # Shared token for the demo application's internal coordination endpoints.
    demo_app_internal_token: str = ""

    # Timeouts (seconds) for outbound health and connection probes
    probe_timeout_seconds: float = 5.0

    # --- Phase 2: backup repository -------------------------------------
    # A dedicated bucket, kept separate from any source application bucket,
    # reached with its own scoped credentials.
    backup_s3_endpoint_url: str = "http://seaweedfs:8333"
    backup_s3_region: str = "us-east-1"
    backup_s3_access_key: str = "backupaccesskey"
    backup_s3_secret_key: str = "backupsecretkey123"
    backup_repository_bucket: str = "recoverability-backups"

    # --- Phase 2: backup engine ------------------------------------------
    pg_dump_path: str = "pg_dump"
    pg_dump_timeout_seconds: int = 1800
    backup_work_dir: str = "/var/lib/recoverabilitylab/work"
    # Streaming chunk size used for checksum computation and transfers.
    transfer_chunk_bytes: int = 1024 * 1024

    # --- Phase 2: coordinated write pause ---------------------------------
    write_pause_lease_seconds: int = 900
    write_pause_drain_timeout_seconds: float = 30.0

    # --- Phase 2: worker and scheduler ------------------------------------
    backup_worker_enabled: bool = True
    backup_worker_poll_seconds: float = 2.0
    scheduler_enabled: bool = True
    scheduler_poll_seconds: float = 30.0

    # --- Phase 3: recovery verification -----------------------------------
    # The control plane never touches the isolated recovery environment
    # itself. It dispatches to the verification worker and records results,
    # so it holds no recovery database or recovery storage credentials.
    verifier_base_url: str = "http://verifier:8002"
    verifier_internal_token: str = ""
    verification_enabled: bool = True
    verification_worker_enabled: bool = True
    verification_worker_poll_seconds: float = 2.0
    # Hard ceiling on a single verification run. A run still executing past
    # this point is abandoned and recorded as ERROR (an infrastructure
    # problem), never as a failed backup.
    verification_timeout_seconds: int = 1800
    # How often the control plane polls the verifier for run progress.
    verifier_poll_seconds: float = 2.0
    verifier_request_timeout_seconds: float = 30.0

    # --- Phase 4: research dataset generation -----------------------------
    # Research mode is off by default. With it off, every research write
    # path, fault-injection operation and generation endpoint refuses to
    # run, and the research connection references are not offered.
    research_mode_enabled: bool = False
    # Shared secret required by the research management endpoints. The
    # research runner holds it; the browser never does.
    research_internal_token: str = ""

    # Research PostgreSQL (reference name: research_postgres). A separate
    # server from the demo database, so a controlled schema fault can never
    # damage the demonstration application.
    research_postgres_host: str = "research-postgres"
    research_postgres_port: int = 5432
    research_postgres_db: str = "researchdb"
    research_postgres_user: str = "research_app"
    research_postgres_password: str = ""

    # Research object storage (reference name: research_s3). A dedicated
    # bucket on the development storage instance, reached with its own
    # scoped identity.
    research_s3_endpoint_url: str = "http://seaweedfs:8333"
    research_s3_region: str = "us-east-1"
    research_s3_access_key: str = ""
    research_s3_secret_key: str = ""
    research_s3_bucket: str = "research-invoices"

    # Research application service (reference name: research_app_health).
    research_app_base_url: str = "http://research_app:8001"
    research_app_internal_token: str = ""

    # Where dataset exports are written inside the backend container.
    research_data_dir: str = "/var/lib/recoverabilitylab/research"
    # Bounds on a single research run. These are refused at the API, not
    # merely warned about, so a misconfigured run cannot fill the disk.
    research_max_scenarios_per_run: int = 1000
    research_max_storage_mb: int = 20480
    research_max_duration_minutes: int = 1440

    # --- Phase 5: machine learning risk prediction -------------------------
    # Inference is read-only and harmless, so it is on by default. Training
    # is a CLI operation and is never exposed as a public service.
    ml_enabled: bool = True
    # Where model artifacts live inside the backend container. Only
    # artifacts under this directory are ever loaded: joblib deserialisation
    # executes code, so the loader refuses any path outside it.
    ml_models_dir: str = "/var/lib/recoverabilitylab/models"
    # Risk bands applied to the calibrated failure probability. These are
    # development defaults until a real dataset supports choosing them from
    # validation evidence; the API labels them as such.
    ml_risk_threshold_medium: float = 0.30
    ml_risk_threshold_high: float = 0.60
    ml_risk_threshold_critical: float = 0.85
    # Refuse to train when the dataset cannot support a defensible
    # procedure, rather than producing a model nobody should trust.
    ml_min_training_rows: int = 40
    ml_min_training_groups: int = 6
    ml_min_positive_rows: int = 8
    # Size of the seeded bootstrap ensemble used for uncertainty.
    ml_uncertainty_ensemble_size: int = 7
    # Hard ceiling on a batch prediction request.
    ml_max_batch_size: int = 200

    # --- Phase 6: verification scheduling ---------------------------------
    # The verification scheduler thread drives approved plans and generates
    # plans for enabled verification policies. Disabling it stops dispatch;
    # it never deletes or rewrites a plan.
    verification_scheduler_enabled: bool = True
    verification_scheduler_poll_seconds: float = 15.0
    # Global switch for the AUTOMATIC execution mode. While false, a plan
    # generated for an AUTOMATIC policy is left as a DRAFT for a person to
    # approve, exactly as in MANUAL_APPROVAL mode.
    scheduling_automatic_execution_allowed: bool = False
    # Cost-estimation development defaults, used only while too little real
    # verification history exists. They are not measurements.
    scheduling_default_cost_seconds: int = 600
    scheduling_setup_overhead_seconds: int = 120
    scheduling_throughput_bytes_per_second: int = 20_000_000
    scheduling_per_object_seconds: float = 0.25
    scheduling_min_history_samples: int = 3
    scheduling_history_window: int = 20
    # Absolute ceilings on any policy or plan request.
    scheduling_max_budget_seconds: int = 86_400
    scheduling_max_tests_per_plan: int = 50
    scheduling_max_candidates: int = 500

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allow_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> ControlPlaneSettings:
    return ControlPlaneSettings()


@lru_cache(maxsize=1)
def get_database_registry() -> dict[str, DatabaseConnection]:
    s = get_settings()
    registry = {
        "demo_postgres": DatabaseConnection(
            ref="demo_postgres",
            label="Demo company PostgreSQL (invoice management)",
            host=s.demo_postgres_host,
            port=s.demo_postgres_port,
            database=s.demo_postgres_db,
            username=s.demo_postgres_user,
            password=s.demo_postgres_password,
        )
    }
    # The research workload is only reachable when research mode is on, so a
    # normal deployment cannot register an application against it.
    if s.research_mode_enabled and s.research_postgres_password:
        registry["research_postgres"] = DatabaseConnection(
            ref="research_postgres",
            label="Research synthetic workload PostgreSQL (disposable)",
            host=s.research_postgres_host,
            port=s.research_postgres_port,
            database=s.research_postgres_db,
            username=s.research_postgres_user,
            password=s.research_postgres_password,
        )
    return registry


@lru_cache(maxsize=1)
def get_storage_registry() -> dict[str, StorageConnection]:
    s = get_settings()
    registry = {
        "demo_s3": StorageConnection(
            ref="demo_s3",
            label="Demo company SeaweedFS S3-compatible storage",
            endpoint_url=s.demo_s3_endpoint_url,
            region=s.demo_s3_region,
            access_key=s.demo_s3_access_key,
            secret_key=s.demo_s3_secret_key,
            default_bucket=s.demo_s3_bucket,
        )
    }
    if s.research_mode_enabled and s.research_s3_secret_key:
        registry["research_s3"] = StorageConnection(
            ref="research_s3",
            label="Research synthetic workload object storage (disposable)",
            endpoint_url=s.research_s3_endpoint_url,
            region=s.research_s3_region,
            access_key=s.research_s3_access_key,
            secret_key=s.research_s3_secret_key,
            default_bucket=s.research_s3_bucket,
        )
    return registry


@lru_cache(maxsize=1)
def get_backup_repository() -> StorageConnection:
    """The dedicated backup repository connection.

    This is deliberately *not* part of :func:`get_storage_registry`: the
    repository is RecoverabilityLab's own storage, not a protected
    application's storage, and an application can never be registered
    against it.
    """
    s = get_settings()
    return StorageConnection(
        ref="backup_repository",
        label="RecoverabilityLab backup repository",
        endpoint_url=s.backup_s3_endpoint_url,
        region=s.backup_s3_region,
        access_key=s.backup_s3_access_key,
        secret_key=s.backup_s3_secret_key,
        default_bucket=s.backup_repository_bucket,
    )


@lru_cache(maxsize=1)
def get_allowed_health_check_urls() -> dict[str, str]:
    """Allowlist of health-check URLs the control plane may call.

    Mapping of ``reference name -> absolute URL``. Only configured development
    resources are reachable; arbitrary URL fetching is not supported.
    """
    s = get_settings()
    allowed = {"demo_app_health": f"{s.demo_app_base_url.rstrip('/')}/health"}
    if s.research_mode_enabled:
        allowed["research_app_health"] = (
            f"{s.research_app_base_url.rstrip('/')}/health"
        )
    return allowed


@dataclass(frozen=True)
class CoordinationEndpoint:
    """A protected application's internal write-pause endpoint.

    Phase 2 reached exactly one application and could hard-code it. Phase 4
    adds a second (the research workload), so the endpoint is resolved from
    the application's health-check reference rather than from a single
    global setting. No new column was needed on the application record, and
    the set of reachable endpoints stays a server-side allowlist.
    """

    ref: str
    base_url: str
    token: str


@lru_cache(maxsize=1)
def get_coordination_registry() -> dict[str, CoordinationEndpoint]:
    s = get_settings()
    endpoints = {
        "demo_app_health": CoordinationEndpoint(
            ref="demo_app_health",
            base_url=s.demo_app_base_url,
            token=s.demo_app_internal_token,
        )
    }
    if s.research_mode_enabled:
        endpoints["research_app_health"] = CoordinationEndpoint(
            ref="research_app_health",
            base_url=s.research_app_base_url,
            token=s.research_app_internal_token,
        )
    return endpoints


def resolve_coordination_endpoint(health_check_ref: str) -> CoordinationEndpoint:
    """Find the write-pause endpoint for an application.

    Falls back to the demo application's endpoint for any reference recorded
    before Phase 4, which keeps every existing registration working.
    """
    registry = get_coordination_registry()
    endpoint = registry.get(health_check_ref)
    if endpoint is not None:
        return endpoint
    return registry["demo_app_health"]


@lru_cache(maxsize=1)
def get_research_storage() -> StorageConnection:
    """The research workload's object storage, as a connection object.

    Separate from :func:`get_storage_registry` so research code can reach it
    without research mode having to expose it for application registration.
    """
    s = get_settings()
    return StorageConnection(
        ref="research_s3",
        label="Research synthetic workload object storage (disposable)",
        endpoint_url=s.research_s3_endpoint_url,
        region=s.research_s3_region,
        access_key=s.research_s3_access_key,
        secret_key=s.research_s3_secret_key,
        default_bucket=s.research_s3_bucket,
    )


def resolve_health_check_url(value: str) -> str:
    """Resolve a health-check reference or allowlisted URL.

    Accepts either a reference name from :func:`get_allowed_health_check_urls`
    or an exact URL already present in that allowlist. Anything else is
    rejected so the control plane cannot be pointed at arbitrary hosts.
    """
    allowed = get_allowed_health_check_urls()
    if value in allowed:
        return allowed[value]
    if value in allowed.values():
        return value
    raise ValueError(
        "health_check_url must be one of the configured references "
        f"{sorted(allowed)} or their configured URLs"
    )


def is_http_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)
