"""
Centralized configuration module for Trial Call Center Bot.

Loads all environment variables, validates required keys, and provides
typed access via a Config dataclass. The application refuses to start
if mandatory encryption keys are missing.

Requirements: 17.3, 17.7, 18.1
"""

import os
import sys
import logging
from dataclasses import dataclass

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Load .env file early so all getenv calls pick up file-based values
load_dotenv()


@dataclass(frozen=True)
class Config:
    """Typed, immutable application configuration loaded from environment variables."""

    # --- Telegram Bot ---
    bot_token: str
    super_admin_id: int

    # --- Database ---
    database_url: str
    db_pool_size: int
    db_max_overflow: int

    # --- Asterisk AMI ---
    ami_host: str
    ami_port: int
    ami_username: str
    ami_password: str

    # --- Asterisk ARI ---
    ari_host: str
    ari_port: int
    ari_username: str
    ari_password: str
    ari_app: str

    # --- Encryption (mandatory) ---
    encryption_key: str
    file_encryption_key: str

    # --- Recording storage ---
    recording_store_path: str
    disk_threshold: float

    # --- Rate limiting ---
    ami_ari_rate_limit: int


def _require_env(name: str) -> str:
    """Return the value of an environment variable or raise with a clear message."""
    value = os.getenv(name)
    if not value:
        raise EnvironmentError(
            f"Required environment variable {name} is missing or empty. "
            "The application cannot start without it."
        )
    return value


def load_config() -> Config:
    """Build a Config instance from environment variables.

    Raises
    ------
    EnvironmentError
        If any required variable (especially ENCRYPTION_KEY or
        FILE_ENCRYPTION_KEY) is missing.
    SystemExit
        Logs the error and terminates the process when a required key
        is absent, fulfilling Requirement 17.7.
    """
    try:
        config = Config(
            # Telegram
            bot_token=_require_env("BOT_TOKEN"),
            super_admin_id=int(_require_env("SUPER_ADMIN_ID")),

            # Database
            database_url=os.getenv("DATABASE_URL", "sqlite+aiosqlite:///bot.db"),
            db_pool_size=int(os.getenv("DB_POOL_SIZE", "20")),
            db_max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "10")),

            # AMI
            ami_host=os.getenv("AMI_HOST", "localhost"),
            ami_port=int(os.getenv("AMI_PORT", "5038")),
            ami_username=os.getenv("AMI_USERNAME", ""),
            ami_password=os.getenv("AMI_PASSWORD", ""),

            # ARI
            ari_host=os.getenv("ARI_HOST", "localhost"),
            ari_port=int(os.getenv("ARI_PORT", "8088")),
            ari_username=os.getenv("ARI_USERNAME", ""),
            ari_password=os.getenv("ARI_PASSWORD", ""),
            ari_app=os.getenv("ARI_APP", "trial_ccaas"),

            # Encryption – mandatory, app refuses to start without them (Req 17.7)
            encryption_key=_require_env("ENCRYPTION_KEY"),
            file_encryption_key=_require_env("FILE_ENCRYPTION_KEY"),

            # Recording storage
            recording_store_path=os.getenv(
                "RECORDING_STORE_PATH", "/var/spool/asterisk/recording"
            ),
            disk_threshold=float(os.getenv("DISK_THRESHOLD", "0.9")),

            # Rate limiting (Req 18.4)
            ami_ari_rate_limit=int(os.getenv("AMI_ARI_RATE_LIMIT", "50")),
        )
    except EnvironmentError as exc:
        logger.error("Configuration error: %s", exc)
        sys.exit(1)
    except (ValueError, TypeError) as exc:
        logger.error("Invalid configuration value: %s", exc)
        sys.exit(1)

    logger.info("Configuration loaded successfully.")
    return config
