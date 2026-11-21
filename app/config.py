from __future__ import annotations

from datetime import date
from functools import lru_cache
from typing import ClassVar
from pathlib import Path

from pydantic import Field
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
    version: str = "0.8.0"
    db_path: Path = Path("data/teamplane.db")
    artifact_dir: Path = Path("data/artifacts")
    export_dir: Path = Path("data/exports")
    mcp_config_path: Path = Path("data/mcp_servers.json")
    credential_path: Path = Path("data/credentials.json")
    skill_state_path: Path = Path("data/skills.json")
    demo_seed: bool = True
    member_webhooks: dict[str, str] = Field(default_factory=dict)

    # --- model -----------------------------------------------------------------
    llm_api_key: str | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4.1-mini"
    # A second endpoint used only when the primary fails transport-level retries.
    llm_fallback_api_key: str | None = None
    llm_fallback_base_url: str | None = None
    llm_fallback_model: str | None = None
    # Reasoning / vision routes are optional; empty means "use llm_model".
    llm_reasoning_model: str = ""
    llm_vision_model: str = ""
    llm_image_model: str = ""

    llm_timeout_seconds: float = 120.0
    llm_request_timeout_seconds: float = 180.0
    llm_max_transport_retries: int = 4
    llm_max_output_retries: int = 3
    llm_max_tool_retries: int = 3
    # auto | tool | prompted — how structured output is obtained from the model.
    llm_output_mode: str = "auto"
    llm_stream: bool = True
    llm_show_reasoning: bool = True
    llm_max_context_chars: int = 24000

    # --- demo / auth -----------------------------------------------------------
    demo_mode: bool = True
    demo_access_code: str = ""
    demo_default_member_role: str = "leader"

    # --- integration -----------------------------------------------------------
    sjtu_mcp_url: str = "https://mcp.sjtu.edu.cn/mcp"
    sjtu_mcp_cookie: str = ""
    canvas_base_url: str = ""
    canvas_api_token: str = ""

    # Timezone only affects display; storage is UTC ISO-8601.
    display_timezone: str = "Asia/Shanghai"

    # Delivery milestones. These are not deadlines for rules; they are context
    # handed to the model so the same artifact is read differently by phase.
    proposal_due: date = date(2026, 11, 25)
    build_due: date = date(2026, 12, 10)
    demo_due: date = date(2026, 12, 23)

    def ensure_directories(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        self.export_dir.mkdir(parents=True, exist_ok=True)

    # Model routing. A single gateway usually serves several models with different
    # strengths, so "the chat model" is not always the right model for a thinking
    # task or for reading an image. Explicit settings win; otherwise we fall back
    # to the gateway's known routes, then to the chat model itself.
    SJTU_GATEWAY_HOST: ClassVar[str] = "models.sjtu.edu.cn"
    SJTU_REASONING_MODEL: ClassVar[str] = "deepseek-reasoner"
    SJTU_VISION_MODEL: ClassVar[str] = "qwen"

    @property
    def is_sjtu_gateway(self) -> bool:
        return self.SJTU_GATEWAY_HOST in (self.llm_base_url or "")

    @property
    def reasoning_model(self) -> str:
        if self.llm_reasoning_model:
            return self.llm_reasoning_model
        return self.SJTU_REASONING_MODEL if self.is_sjtu_gateway else self.llm_model

    @property
    def vision_model(self) -> str:
        if self.llm_vision_model:
            return self.llm_vision_model
        return self.SJTU_VISION_MODEL if self.is_sjtu_gateway else self.llm_model


@lru_cache
def get_settings() -> Settings:
    return Settings()
