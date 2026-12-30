"""Settings from environment variables. Secrets are never in the environment, only paths."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_SYSTEMS = frozenset({"formbricks", "google_forms", "file"})


@dataclass(frozen=True)
class Settings:
    sources: dict[str, str]  # source_instance -> source_system, e.g. formbricks_main -> formbricks
    secrets_dir: Path = Path("/run/secrets")
    db_host: str = "postgres"
    db_port: int = 5432
    db_name: str = "warehouse"
    db_user: str = "ingest_rw"
    db_password_file: Path = Path("/run/secrets/ingest_rw_password")
    max_body_bytes: int = 512 * 1024
    timestamp_tolerance_seconds: int = 300
    rate_per_second: float = 50.0
    pool_max: int = 10
    max_upload_bytes: int = 20 * 1024 * 1024
    sources_dir: Path = Path("/app/config/sources")

    def secret_path(self, instance: str) -> Path:
        return self.secrets_dir / f"{instance}_webhook_secret"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        sources: dict[str, str] = {}
        for item in env.get("RECEIVER_SOURCES", "formbricks_main=formbricks").split(","):
            instance, _, system = item.strip().partition("=")
            if not instance.replace("_", "").isalnum() or instance != instance.lower():
                raise ValueError(
                    f"bad source instance name: {instance!r} (use lowercase a-z, 0-9, _)"
                )
            if system not in SUPPORTED_SYSTEMS:
                raise ValueError(f"unsupported source system for {instance!r}: {system!r}")
            sources[instance] = system
        return cls(
            sources=sources,
            secrets_dir=Path(env.get("SECRETS_DIR", "/run/secrets")),
            db_host=env.get("DB_HOST", "postgres"),
            db_port=int(env.get("DB_PORT", "5432")),
            db_name=env.get("DB_NAME", "warehouse"),
            db_user=env.get("DB_USER", "ingest_rw"),
            db_password_file=Path(
                env.get("INGEST_RW_PASSWORD_FILE", "/run/secrets/ingest_rw_password")
            ),
            max_body_bytes=int(env.get("MAX_BODY_BYTES", str(512 * 1024))),
            timestamp_tolerance_seconds=int(env.get("TIMESTAMP_TOLERANCE_SECONDS", "300")),
            rate_per_second=float(env.get("RATE_LIMIT_PER_SECOND", "50")),
            sources_dir=Path(env.get("SOURCES_DIR", "/app/config/sources")),
        )
