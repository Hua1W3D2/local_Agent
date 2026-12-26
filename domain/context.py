from dataclasses import dataclass, field
from typing import Generic, TypeVar

from pydantic import BaseModel

from domain.session import Message
from domain.tool import Tool

T = TypeVar("T", bound=BaseModel)


@dataclass
class Context(Generic[T]):
    instruction: str
    output_type: type[T]
    messages: list[Message] = field(default_factory=list)
    tools: list[Tool] = field(default_factory=list)
