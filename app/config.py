"""Service configuration, read from environment variables only."""

from dataclasses import dataclass, field
from typing import Any, Self

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Buckets for unplanned PRs, by label name (any case). A PR with labels in several buckets goes
# to the first one listed here. PRs with none of these labels are "other".
LABEL_BUCKETS: tuple[tuple[str, frozenset[str]], ...] = (
    ("bug", frozenset({"bug", "fix"})),
    ("feature", frozenset({"enhancement", "feature"})),
    ("dependencies", frozenset({"dependencies", "deps"})),
    ("chore", frozenset({"chore", "ci", "docs", "refactor"})),
)


JSON_SCHEMA = "json_schema"  # the server constrains decoding to the schema
TOOL_CALL = "tool_call"  # a forced tool call whose parameters are the schema


# A model service and how to call it.
@dataclass(frozen=True)
class Provider:
    name: str
    label: str
    # Fixed by server config. No request can change where a call goes.
    base_url: str
    structured_output: str
    timeout_seconds: float
    # The environment variable holding a fallback key; None means no key is used at all.
    key_variable: str | None = None
    request_options: dict[str, Any] = field(default_factory=dict)
    unreachable_message: str = ""

    @property
    def missing_key_message(self) -> str:
        return (
            f"No API key for {self.label}: send the X-LLM-API-Key header or set {self.key_variable}"
        )

    # Whether this provider needs an API key.
    @property
    def needs_key(self) -> bool:
        return self.key_variable is not None


# One model that a request may choose.
@dataclass(frozen=True)
class Model:
    id: str  # what a request names, and what is sent to the provider
    provider: str
    label: str


# The four providers: the local server and three hosted ones.
def providers(settings: "Settings") -> dict[str, Provider]:
    local = Provider(
        name="local",
        label="Local model",
        base_url=settings.local_llm_base_url,
        structured_output=JSON_SCHEMA,
        timeout_seconds=120,
        # A small model answers better and much faster without a "thinking" preamble.
        request_options={
            "temperature": 0.2,
            "max_tokens": 2048,
            "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        },
        unreachable_message=(
            f"Local model server not reachable at {settings.local_llm_base_url}. Start it with "
            "`docker compose --profile local-llm up` or "
            f"`llama-server -hf {settings.local_llm_hf_repo} --jinja --port 8080`"
        ),
    )
    hosted = [
        ("groq", "Groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
        ("openai", "OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY"),
        ("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    ]
    return {
        local.name: local,
        **{
            name: Provider(
                name=name,
                label=label,
                base_url=url,
                structured_output=TOOL_CALL,
                timeout_seconds=60,
                key_variable=variable,
                unreachable_message=f"Could not reach {label}",
            )
            for name, label, url, variable in hosted
        },
    }


def models(settings: "Settings") -> list[Model]:
    """The allowlist. The first entry is the default."""
    return [
        Model(settings.local_llm_hf_repo, "local", "Local model (llama-server)"),
        Model("llama-3.3-70b-versatile", "groq", "Llama 3.3 70B on Groq"),
        Model("gpt-4o-mini", "openai", "GPT-4o mini"),
        Model("meta-llama/llama-3.3-70b-instruct", "openrouter", "Llama 3.3 70B on OpenRouter"),
    ]


# All settings, read from environment variables.
class Settings(BaseSettings):
    # hide_input_in_errors: a startup validation error must never print a token.
    # env_ignore_empty: `GROQ_API_KEY=` copied from .env.example means "not set".
    model_config = SettingsConfigDict(env_ignore_empty=True, hide_input_in_errors=True)

    github_token: SecretStr | None = None
    # How far back each read of GitHub goes. Small on purpose: every read fetches it all again.
    sync_window_days: int = 30

    # LLM. The default provider is a local llama-server and needs no key.
    local_llm_base_url: str = "http://localhost:8080/v1"
    local_llm_hf_repo: str = "bartowski/Qwen_Qwen3-4B-GGUF:Q4_K_M"
    # Hosted providers (optional): fallbacks when a request carries no key.
    openai_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None

    # Optional Postgres for saved reports. A secret, since the address can hold a password.
    database_url: SecretStr | None = None

    log_level: str = "INFO"

    # Stop at startup if the token is missing or the window is out of range.
    @model_validator(mode="after")
    def check_required(self) -> Self:
        if not self.github_token:
            raise ValueError("GITHUB_TOKEN is missing")
        if self.database_url and not self.database_url.get_secret_value().startswith(
            ("postgresql://", "postgres://")
        ):
            raise ValueError("DATABASE_URL must start with postgresql://")
        if not 7 <= self.sync_window_days <= 90:
            raise ValueError("SYNC_WINDOW_DAYS must be between 7 and 90")
        return self
