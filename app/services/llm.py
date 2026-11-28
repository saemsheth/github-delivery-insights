"""Choose a model, find its key and client, and get a checked structured answer from it."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx
from pydantic import ValidationError

# Re-exported: the API layer handles it but may not import a client module.
from app.clients.llm.base import LLMError as LLMError
from app.clients.llm.base import Message, ToolSpec
from app.clients.llm.openai_adapter import OpenAIChatClient
from app.config import Model, Provider, Settings, models, providers

logger = logging.getLogger(__name__)

AVAILABILITY_TIMEOUT = 2.0
AVAILABILITY_TTL = 30.0


# The requested model is not on the allowed list.
class UnknownModel(ValueError):
    pass


class InvalidReply(Exception):
    """The model's answer failed its checks twice."""


# The model chosen for one request, with what is needed to call it.
@dataclass(frozen=True)
class Choice:
    model: Model
    provider: Provider
    client: OpenAIChatClient
    api_key: str | None


# What the dashboard is told about a model.
@dataclass(frozen=True)
class ModelInfo:
    id: str
    provider: str
    label: str
    needs_key: bool
    available: bool
    unavailable_reason: str | None


# Picks the model, its key and its client.
class LLMGateway:
    # Load the providers and models; clients are made when first used.
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.providers = providers(settings)
        self.models = models(settings)
        self._clients: dict[str, OpenAIChatClient] = {}
        self._local_checked: tuple[float, bool] | None = None

    def choose(self, model_id: str | None, header_key: str | None) -> Choice:
        """The default model when none is named. Only listed models are allowed."""
        wanted = model_id or self.models[0].id
        model = next((m for m in self.models if m.id == wanted), None)
        if model is None:
            allowed = ", ".join(m.id for m in self.models)
            raise UnknownModel(f"Unknown model. Choose one of: {allowed}")
        provider = self.providers[model.provider]
        if provider.name not in self._clients:
            self._clients[provider.name] = OpenAIChatClient(provider)
        return Choice(
            model, provider, self._clients[provider.name], self._key(provider, header_key)
        )

    # Fail now, before any slow work, if the chosen model needs a key and there is none.
    def require_key(self, choice: Choice) -> None:
        if choice.provider.needs_key and not choice.api_key:
            raise LLMError(401, choice.provider.missing_key_message)

    # Header key first, then the environment; the local model gets none.
    def _key(self, provider: Provider, header_key: str | None) -> str | None:
        if provider.key_variable is None:
            return None  # the local provider ignores any key
        if header_key:
            return header_key
        stored = getattr(self._settings, provider.key_variable.lower())
        return stored.get_secret_value() if stored else None

    # All allowed models and whether each can be used now.
    async def list_models(self) -> list[ModelInfo]:
        local_up = await self._local_available()
        listed = []
        for model in self.models:
            provider = self.providers[model.provider]
            # Hosted providers are not probed: they need the caller's key.
            available = local_up if provider.name == "local" else True
            listed.append(
                ModelInfo(
                    id=model.id,
                    provider=provider.name,
                    label=model.label,
                    needs_key=provider.needs_key,
                    available=available,
                    unavailable_reason=None if available else provider.unreachable_message,
                )
            )
        return listed

    # Ask the local server whether it is up, reusing the answer for a short time.
    async def _local_available(self) -> bool:
        now = time.monotonic()
        if self._local_checked and now - self._local_checked[0] < AVAILABILITY_TTL:
            return self._local_checked[1]
        url = f"{self.providers['local'].base_url.rstrip('/')}/models"
        try:
            async with httpx.AsyncClient(timeout=AVAILABILITY_TIMEOUT) as http:
                up = (await http.get(url)).status_code == 200
        except httpx.HTTPError:
            up = False
        self._local_checked = (now, up)
        return up


def validation_problems(error: ValidationError) -> list[str]:
    """What was wrong with an answer's shape, without quoting the answer."""
    return [
        f"{'.'.join(str(part) for part in e['loc']) or 'answer'}: {e['msg']}"
        for e in error.errors(include_input=False)
    ][:10]


async def ask_structured[T](
    choice: Choice,
    messages: list[Message],
    tool: ToolSpec,
    check: Callable[[str], tuple[T | None, list[str]]],
    purpose: str,
) -> T:
    """Ask, check the answer, and retry once with the problems listed.

    `check` takes the answer's JSON text and returns the result, or None with the problems.
    """
    conversation = list(messages)
    for _ in range(2):
        started = time.perf_counter()
        reply = await choice.client.complete(conversation, tool, choice.model.id, choice.api_key)
        # Never the prompt, the answer or the key.
        logger.info(
            "llm call",
            extra={
                "purpose": purpose,
                "provider": choice.provider.name,
                "model": choice.model.id,
                "prompt_tokens": reply.usage.prompt_tokens,
                "completion_tokens": reply.usage.completion_tokens,
                "latency_ms": round((time.perf_counter() - started) * 1000),
            },
        )
        call = next((c for c in reply.tool_calls if c.name == tool.name), None)
        if call is None:
            answer, problems = reply.content or "", [f"call `{tool.name}` with your answer"]
        else:
            answer = call.arguments
            result, problems = check(answer)
            if result is not None:
                return result
        logger.warning(
            "llm answer rejected", extra={"purpose": purpose, "problem_count": len(problems)}
        )
        conversation += [
            Message("assistant", answer or "(no answer)"),
            Message(
                "user",
                "That answer was rejected. Problems:\n- "
                + "\n- ".join(problems)
                + "\nAnswer again, fixing every problem.",
            ),
        ]
    raise InvalidReply(f"The model did not give a valid {purpose} answer after one retry")
