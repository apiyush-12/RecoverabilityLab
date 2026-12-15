"""Configuration for the demonstration invoice-management application."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class DemoAppSettings(BaseSettings):
    """Environment-driven configuration.

    All values come from environment variables so that no credential is ever
    hard-coded in the source tree.
    """

    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    # PostgreSQL
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_user: str = "invoice_app"
    postgres_password: str = "change_me"
    postgres_db: str = "invoicedb"

    # S3-compatible object storage
    s3_endpoint_url: str = "http://seaweedfs:8333"
    s3_access_key: str = "devaccesskey"
    s3_secret_key: str = "devsecretkey123"
    s3_region: str = "us-east-1"
    s3_bucket: str = "company-invoices"

    # Behaviour
    log_level: str = "INFO"
    seed_on_startup: bool = True
    invoice_prefix: str = "invoices"

    # Shared token required by the internal backup-coordination endpoints.
    # Empty disables internal coordination entirely.
    internal_api_token: str = ""

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg2://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache(maxsize=1)
def get_settings() -> DemoAppSettings:
    return DemoAppSettings()
