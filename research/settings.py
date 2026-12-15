"""Research runner configuration.

Every credential here points at a disposable research resource. There is
intentionally no setting for the demonstration application's database, its
object storage, or the backup repository: the runner cannot reach any of
them even if a bug tried to, which is the same credential-shaped isolation
the Phase 3 verification worker uses.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class RunnerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    app_name: str = "RecoverabilityLab research runner"
    log_level: str = "INFO"

    # Refuses to do anything unless this is explicitly true.
    research_mode_enabled: bool = False

    # --- Control plane -----------------------------------------------------
    control_plane_base_url: str = "http://backend:8000"
    research_internal_token: str = ""
    control_plane_timeout_seconds: float = 60.0

    # --- Research PostgreSQL (disposable synthetic workloads) -------------
    research_postgres_host: str = "research-postgres"
    research_postgres_port: int = 5432
    research_postgres_db: str = "researchdb"
    research_postgres_user: str = "research_app"
    research_postgres_password: str = ""

    # --- Research object storage (disposable synthetic documents) ---------
    research_s3_endpoint_url: str = "http://seaweedfs:8333"
    research_s3_region: str = "us-east-1"
    research_s3_access_key: str = ""
    research_s3_secret_key: str = ""
    research_s3_bucket: str = "research-invoices"

    # --- The registered research application ------------------------------
    # The control plane registration the backup engine captures. Created by
    # the runner on first use if it is absent.
    research_application_id: str = "research-workload"
    research_application_name: str = "Research synthetic invoice workload"
    research_database_connection_ref: str = "research_postgres"
    research_storage_connection_ref: str = "research_s3"
    research_health_check_ref: str = "research_app_health"

    # --- Execution limits --------------------------------------------------
    backup_poll_seconds: float = 3.0
    backup_timeout_seconds: int = 1800
    verification_poll_seconds: float = 5.0
    verification_timeout_seconds: int = 2400
    scenario_timeout_seconds: int = 2400
    # Pause between scenarios, giving the shared recovery environment time to
    # finish its own cleanup before the next run claims it.
    inter_scenario_pause_seconds: float = 2.0

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg2://{self.research_postgres_user}:"
            f"{self.research_postgres_password}@{self.research_postgres_host}:"
            f"{self.research_postgres_port}/{self.research_postgres_db}"
        )


@lru_cache(maxsize=1)
def get_settings() -> RunnerSettings:
    return RunnerSettings()


@dataclass(frozen=True)
class ResearchResources:
    """The only resources this process is allowed to modify."""

    database: str
    bucket: str
    application_id: str


def owned_resources() -> ResearchResources:
    settings = get_settings()
    return ResearchResources(
        database=settings.research_postgres_db,
        bucket=settings.research_s3_bucket,
        application_id=settings.research_application_id,
    )


def collect_secrets() -> list[str]:
    """Strings that must never appear in a log line or an error message."""
    settings = get_settings()
    values = [
        settings.research_internal_token,
        settings.research_postgres_password,
        settings.research_s3_access_key,
        settings.research_s3_secret_key,
    ]
    return [value for value in values if value]
