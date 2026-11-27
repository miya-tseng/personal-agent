from collections.abc import Sequence
from dataclasses import dataclass

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_google_genai import ChatGoogleGenerativeAI

from personal_agent.config import Settings

GEMINI_TIMEOUT_SECONDS = 15
GEMINI_MAX_RETRIES = 0
GEMINI_MAX_OUTPUT_TOKENS = 8192
ANTHROPIC_MAX_TOKENS = 16000

ChatRunnable = Runnable[LanguageModelInput, AIMessage]


@dataclass(frozen=True)
class ModelSetup:
    models: tuple[BaseChatModel, ...]
    caches_system_prompt: bool = False

    @property
    def lightest(self) -> BaseChatModel:
        return self.models[-1]

    def with_tools(self, tools: Sequence[BaseTool]) -> ChatRunnable:
        primary, *fallbacks = [model.bind_tools(tools) for model in self.models]
        return primary.with_fallbacks(fallbacks) if fallbacks else primary

    def plain(self) -> ChatRunnable:
        primary, *fallbacks = self.models
        return primary.with_fallbacks(fallbacks) if fallbacks else primary

    def system_message(self, prompt: str) -> SystemMessage:
        if not self.caches_system_prompt:
            return SystemMessage(content=prompt)
        return SystemMessage(content=[{"type": "text", "text": prompt, "cache_control": {"type": "ephemeral"}}])


def _gemini(model_name: str) -> ChatGoogleGenerativeAI:
    return ChatGoogleGenerativeAI(
        model=model_name,
        max_output_tokens=GEMINI_MAX_OUTPUT_TOKENS,
        timeout=GEMINI_TIMEOUT_SECONDS,
        max_retries=GEMINI_MAX_RETRIES,
    )


def _anthropic(settings: Settings) -> ChatAnthropic:
    return ChatAnthropic(
        model=settings.model,
        max_tokens=ANTHROPIC_MAX_TOKENS,
        betas=["server-side-fallback-2026-07-01"],
        model_kwargs={"fallbacks": "default"},
    )


def build_models(settings: Settings) -> ModelSetup:
    if settings.llm_provider == "anthropic":
        return ModelSetup(models=(_anthropic(settings),), caches_system_prompt=True)
    return ModelSetup(models=tuple(_gemini(name) for name in (settings.model, *settings.fallback_models)))
