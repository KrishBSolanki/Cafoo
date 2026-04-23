"""
Global configuration for CarbonEmit.
Uses pydantic-settings for type-safe, validated config from env vars.
"""

from pathlib import Path
from typing import Optional
from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    """Application-wide settings loaded from environment variables."""

    # ── Project Paths ──────────────────────────────────────────────
    PROJECT_ROOT: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parent.parent
    )

    # ── API Keys ───────────────────────────────────────────────────
    TAVILY_API_KEY: Optional[str] = None
    ELECTRICITY_MAPS_API_KEY: Optional[str] = None

    # ── Database ───────────────────────────────────────────────────
    DATABASE_URL: str = "sqlite+aiosqlite:///./data/carbonemit.db"
    CHROMA_PERSIST_DIR: str = "./data/vector_store"

    # ── Pipeline Behavior ──────────────────────────────────────────
    MAX_PIPELINE_RETRIES: int = 3
    MIN_CONFIDENCE_THRESHOLD: int = 70
    AUDIT_DISCREPANCY_TOLERANCE: float = 0.15
    MAX_CONCURRENT_AGENTS: int = 4

    # ── Networking ─────────────────────────────────────────────────
    HTTP_TIMEOUT: int = 30
    MAX_HTTP_RETRIES: int = 3
    USER_AGENT: str = (
        "CarbonEmit/1.0 (ESG Research Bot; "
        "+https://github.com/carbonemit)"
    )

    # ── Logging ────────────────────────────────────────────────────
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: str = "json"  # "json" or "console"

    # ── Dashboard ──────────────────────────────────────────────────
    DASHBOARD_HOST: str = "0.0.0.0"
    DASHBOARD_PORT: int = 8000

    # ── Confidence Thresholds ──────────────────────────────────────
    CONFIDENCE_HIGH: int = 80
    CONFIDENCE_MEDIUM: int = 60
    CONFIDENCE_LOW: int = 40

    @property
    def data_dir(self) -> Path:
        return self.PROJECT_ROOT / "data"

    @property
    def raw_data_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def processed_data_dir(self) -> Path:
        return self.data_dir / "processed"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def seed_data_dir(self) -> Path:
        return self.data_dir / "seed"

    def ensure_directories(self):
        """Create all required directories if they don't exist."""
        for d in [
            self.raw_data_dir,
            self.processed_data_dir,
            self.reports_dir,
            self.seed_data_dir,
            Path(self.CHROMA_PERSIST_DIR),
        ]:
            d.mkdir(parents=True, exist_ok=True)

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


# Singleton instance
settings = Settings()
