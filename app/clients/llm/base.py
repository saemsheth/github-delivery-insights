"""The LLM interface. Our own types only: no SDK type leaves the adapter."""

from dataclasses import dataclass
from typing import Any, Literal


# One chat message sent to a model.
@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class ToolSpec:
    """The shape an answer must take: a name and a JSON schema."""

    name: str
    description: str
    parameters: dict[str, Any]


# The structured answer a model gave.
@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: str  # JSON text, not yet validated


# Token counts, used only for logging.
@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0


# A model's reply, in our own shape.
@dataclass(frozen=True)
class Reply:
    content: str | None
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = Usage()


class LLMError(Exception):
    """A provider failure, with the HTTP status our API should answer and a safe message."""

    # Keep the status and the optional retry time beside the message.
    def __init__(self, status: int, message: str, retry_after: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
