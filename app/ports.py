from dataclasses import dataclass, field
from enum import Enum
from typing import Literal, Protocol

from domain.context import Context, T
from domain.session import Session


class Effort(str, Enum):
    OFF = "off"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"
    MAX = "max"


@dataclass(frozen=True)
class ModelSettings:
    model_id: str
    effort: Effort = Effort.HIGH
    max_tokens: int = 32768
    max_tokens_limit: int = 65536

    def __post_init__(self):
        if not 0 < self.max_tokens <= self.max_tokens_limit:
            raise ValueError("模型输出预算必须为正数，且不能超过输出预算上限。")


@dataclass
class ModelDiagnostics:
    """Per-request response metadata; never holds prompts or response content."""

    http_status: int | None = None
    provider_request_id: str | None = None
    response_id: str | None = None
    response_model: str | None = None
    finish_reason: str | None = None
    timeout_kind: Literal["connect", "read", "write", "pool", "unknown"] | None = None
    usage: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelRequestMetrics:
    """Counts only: Unicode characters and full serialized JSON body bytes."""

    message_count: int
    tool_call_count: int
    system_chars: int
    user_chars: int
    assistant_chars: int
    tool_result_chars: int
    tool_arguments_chars: int
    reasoning_chars: int
    tool_schema_chars: int
    request_bytes: int


class RequestMeasurer(Protocol):
    """Optional read-only capability, separate from the required model client."""

    def measure_request(self, context: Context[T], settings: ModelSettings) -> ModelRequestMetrics: ...


class ModelClient(Protocol):
    async def generate(self, context: Context[T], model_settings: ModelSettings, *,
                       diagnostics: ModelDiagnostics | None = None) -> T: ...


class SessionStore(Protocol):
    def list(self) -> list[Session]: ...
    def save(self, session: Session) -> None: ...
    def load(self, session_id: str) -> Session: ...
    def delete(self, session_id: str) -> None: ...
