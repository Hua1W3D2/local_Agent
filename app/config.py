import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, model_validator

from app.ports import Effort

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseModel):
    api_key: str = Field(default="", repr=False)
    base_url: str = "https://api.deepseek.com"
    assistant_model: str = "deepseek-v4-pro"
    assistant_effort: Effort = Effort.HIGH
    assistant_max_tokens: int = Field(default=32768, gt=0)
    assistant_max_tokens_limit: int = Field(default=65536, gt=0)
    # Unset planner fields inherit the matching assistant value at startup.
    planner_model: str | None = Field(default=None, min_length=1)
    planner_effort: Effort | None = None
    planner_max_tokens: int | None = Field(default=None, gt=0)
    planner_max_tokens_limit: int | None = Field(default=None, gt=0)
    reviewer_model: str = "deepseek-flash"
    reviewer_effort: Effort = Effort.OFF
    reviewer_max_tokens: int = Field(default=8192, gt=0)
    reviewer_max_tokens_limit: int = Field(default=16384, gt=0)
    model_timeout: float = Field(default=300, gt=0)
    max_model_retries: int = Field(default=1, ge=0, le=5)
    planner_request_timeout_seconds: float = Field(default=750, gt=0)
    tool_timeout: float = Field(default=60, gt=0)
    training_timeout: float = Field(default=600, gt=0)
    tool_output_limit: int = Field(default=32000, ge=256, le=1000000)
    bash_command_max_chars: int = Field(default=64000, gt=0)
    orchestration: Literal["legacy", "prompts", "verified", "full"] = "full"
    context_chars: int = Field(default=64000, ge=4000)
    session_root: Path = PROJECT_ROOT / "data/sessions"
    workspace: Path = PROJECT_ROOT / "workspace"
    bash_path: str | None = None
    host: str = "127.0.0.1"
    port: int = Field(default=8090, ge=1, le=65535)

    @model_validator(mode="after")
    def resolve_paths(self):
        for suffix in ("model", "effort", "max_tokens", "max_tokens_limit"):
            if getattr(self, f"planner_{suffix}") is None:
                setattr(self, f"planner_{suffix}", getattr(self, f"assistant_{suffix}"))
        for role in ("assistant", "planner", "reviewer"):
            if getattr(self, f"{role}_max_tokens") > getattr(self, f"{role}_max_tokens_limit"):
                raise ValueError(f"{role.upper()}_MAX_TOKENS 不能超过对应的 MAX_TOKENS_LIMIT。")
        for name in ("session_root", "workspace"):
            path = getattr(self, name).expanduser()
            setattr(self, name, (path if path.is_absolute() else PROJECT_ROOT / path).resolve())
        if self.host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("首版仅支持本机访问，HOST 必须为 127.0.0.1、localhost 或 ::1。")
        return self

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(PROJECT_ROOT / ".env")
        names = {"api_key": "DEEPSEEK_API_KEY", "base_url": "DEEPSEEK_BASE_URL",
                 "workspace": "AGENT_WORKSPACE"}
        values = {}
        for name in cls.model_fields:
            value = os.environ.get(names.get(name, name.upper()))
            if value is not None and value.strip():
                values[name] = value
        return cls.model_validate(values)
