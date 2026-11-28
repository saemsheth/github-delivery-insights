"""Chat Completions through the official SDK, for any OpenAI-compatible server."""

from collections.abc import Sequence
from typing import Any

import openai

from app.clients.llm.base import LLMError, Message, Reply, ToolCall, ToolSpec, Usage
from app.config import JSON_SCHEMA, Provider


class OpenAIChatClient:
    """One provider, one fixed base URL taken from server config.

    A structured answer comes back as a tool call whichever way the provider produces it.
    """

    # Set up the SDK for one provider.
    def __init__(self, provider: Provider) -> None:
        self.provider = provider
        # Every argument the SDK would otherwise read from `OPENAI_*` variables is given here
        # or removed per request, so nothing meant for OpenAI reaches another server.
        self._sdk = openai.AsyncOpenAI(
            base_url=provider.base_url,
            api_key="unset",
            timeout=provider.timeout_seconds,
            max_retries=1,  # one retry on 429, 5xx and connection errors
        )

    # Send the messages and require an answer in the tool's shape.
    async def complete(
        self,
        messages: Sequence[Message],
        tool: ToolSpec,
        model: str,
        api_key: str | None,
    ) -> Reply:
        headers: dict[str, Any] = {
            "OpenAI-Organization": openai.Omit(),
            "OpenAI-Project": openai.Omit(),
        }
        sdk = self._sdk
        if not self.provider.needs_key:
            headers["Authorization"] = openai.Omit()
        elif api_key:
            sdk = sdk.with_options(api_key=api_key)
        else:
            raise LLMError(401, self.provider.missing_key_message)

        request: dict[str, Any] = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "extra_headers": headers,
            **self.provider.request_options,
        }
        if self.provider.structured_output == JSON_SCHEMA:
            schema = {"name": tool.name, "schema": tool.parameters, "strict": True}
            request["response_format"] = {"type": "json_schema", "json_schema": schema}
        else:
            function = {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
            request["tools"] = [{"type": "function", "function": function}]
            request["tool_choice"] = {"type": "function", "function": {"name": tool.name}}

        try:
            completion = await sdk.chat.completions.create(**request)
        except openai.OpenAIError as error:
            raise self._translate(error) from error
        return self._reply(completion, tool)

    # Convert the SDK's reply into ours; both answer styles become a tool call.
    def _reply(self, completion: Any, tool: ToolSpec) -> Reply:
        try:
            message = completion.choices[0].message
            calls = tuple(
                ToolCall(call.function.name, call.function.arguments)
                for call in message.tool_calls or []
            )
            content = message.content
        except (AttributeError, IndexError, TypeError) as error:
            raise LLMError(502, f"{self.provider.label} sent an unreadable reply") from error
        if self.provider.structured_output == JSON_SCHEMA and content:
            calls = (ToolCall(tool.name, content),)
        usage = completion.usage
        return Reply(
            content=content,
            tool_calls=calls,
            usage=Usage(usage.prompt_tokens, usage.completion_tokens) if usage else Usage(),
        )

    def _translate(self, error: openai.OpenAIError) -> LLMError:
        """Our status and message. The provider's text is dropped: it can echo input."""
        label = self.provider.label
        if isinstance(error, openai.AuthenticationError | openai.PermissionDeniedError):
            return LLMError(401, f"{label} rejected the API key")
        if isinstance(error, openai.RateLimitError):
            retry_after = error.response.headers.get("retry-after")
            return LLMError(429, f"{label} rate limit reached", retry_after)
        if isinstance(error, openai.APITimeoutError):
            return LLMError(503, f"{label} did not answer in time")
        if isinstance(error, openai.APIConnectionError):
            return LLMError(503, self.provider.unreachable_message)
        if isinstance(error, openai.APIStatusError):
            if error.status_code >= 500:
                return LLMError(503, f"{label} is unavailable ({error.status_code})")
            return LLMError(502, f"{label} rejected the request ({error.status_code})")
        return LLMError(502, f"{label} request failed")
