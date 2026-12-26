from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter

from domain.base import DomainModel, new_id, now
from domain.run import Run


class ToolCall(DomainModel):
    id: str
    tool_name: str
    arguments: dict[str, Any]
    argument_error: str | None = None


class UserMessage(DomainModel):
    type: Literal["user"] = "user"
    id: str = Field(default_factory=new_id)
    text: str
    run_id: str | None = None
    created_at: str = Field(default_factory=now)


class AssistantMessage(DomainModel):
    type: Literal["assistant"] = "assistant"
    id: str = Field(default_factory=new_id)
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    # Provider transport metadata, never included in browser-facing DTOs.
    reasoning_content: str | None = None
    run_id: str | None = None
    step_id: str | None = None
    is_final: bool = False
    created_at: str = Field(default_factory=now)


class ToolResult(DomainModel):
    type: Literal["tool"] = "tool"
    id: str = Field(default_factory=new_id)
    tool_call_id: str
    content: str
    is_error: bool = False
    run_id: str | None = None
    step_id: str | None = None
    created_at: str = Field(default_factory=now)


Message = Annotated[UserMessage | AssistantMessage | ToolResult, Field(discriminator="type")]
message_adapter = TypeAdapter(Message)


def public_message(message: Message) -> dict[str, Any]:
    return message.model_dump(mode="json", exclude={"reasoning_content"})


class Session(DomainModel):
    id: str = Field(default_factory=new_id)
    title: str = "新对话"
    created_at: str = Field(default_factory=now)
    updated_at: str = Field(default_factory=now)
    messages: list[Message] = Field(default_factory=list)
    runs: list[Run] = Field(default_factory=list)

    def append(self, message: Message) -> None:
        self.messages.append(message)
        self.updated_at = now()
