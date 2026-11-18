from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every field can be overridden by TEAMPLANE_* env vars."""

    model_config = SettingsConfigDict(
        env_prefix="TEAMPLANE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "TeamPlane"
    db_path: Path = Path("data/teamplane.db")
    artifact_dir: Path = Path("data/artifacts")
    demo_seed: bool = True

    llm_api_key: str | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4.1-mini"
    llm_timeout_seconds: float = 45.0

    # Timezone only affects display; storage is UTC ISO-8601.
    display_timezone: str = "Asia/Shanghai"

    def ensure_directories(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.artifact_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
