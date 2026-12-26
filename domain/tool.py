from abc import ABC, abstractmethod
from typing import Any


class Tool(ABC):
    name: str
    descriptions: str
    parameters: dict[str, Any]

    def validate_arguments(self, arguments: dict[str, Any]) -> str | None:
        """Return a local validation error before review; never execute the operation."""
        return None

    @abstractmethod
    async def execute(self, arguments: dict[str, Any]) -> str:
        """Return a tool result as text; cancellation must stop active execution."""
