from tests.environment import OWNER_ID

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from types import SimpleNamespace
from typing import cast

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langgraph.prebuilt import ToolNode

from personal_agent.config import Settings, load_settings
from personal_agent.context import UserContext
from personal_agent.graph import Assistant, build_assistant
from personal_agent.graph.models import ModelSetup
from personal_agent.graph.onboarding import ONBOARDING_PREFERENCE, STEP_DONE
from personal_agent.services import Services, build_services
from personal_agent.storage.factory import build_checkpointer


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self

    @property
    def _script(self) -> dict:
        return self.__dict__.setdefault("_script_state", {"replies": [], "seen": [], "delay": 0.0})

    def say(self, *replies: AIMessage) -> None:
        self._script["replies"].extend(replies)

    def set_delay(self, seconds: float) -> None:
        self._script["delay"] = seconds

    @property
    def seen(self) -> list[str]:
        return self._script["seen"]

    async def _agenerate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        humans = [message for message in messages if message.type == "human"]
        text = humans[-1].text if humans else ""
        self.seen.append(text.split("\n", 1)[1] if text.startswith("[現在時間") else text)
        await asyncio.sleep(self._script["delay"])
        reply = self._script["replies"].pop(0) if self._script["replies"] else AIMessage(content="（測試預設回覆）")
        return ChatResult(generations=[ChatGeneration(message=reply)])


@dataclass
class Buddy:
    assistant: Assistant
    services: Services
    model: ScriptedModel

    def user(self, user_id: str, is_owner: bool = True, onboarded: bool = True) -> UserContext:
        if onboarded:
            self.services.storage.preferences.update(user_id, {ONBOARDING_PREFERENCE: STEP_DONE})
        return UserContext(user_id=user_id, is_owner=is_owner)

    def tool(self, name: str, user_id: str = OWNER_ID) -> Callable[..., str]:
        node = cast(ToolNode, self.assistant.chat.nodes["tools"].bound)
        runtime = SimpleNamespace(context=UserContext(user_id=user_id, is_owner=True))
        func = cast(StructuredTool, node.tools_by_name[name]).func
        assert func is not None
        return partial(func, runtime=runtime)

    def thread(self, user_id: str) -> dict:
        return self.assistant.chat.get_state({"configurable": {"thread_id": f"line-{user_id}"}}).values


@pytest.fixture
def settings() -> Settings:
    return load_settings()


@pytest.fixture
def model() -> ScriptedModel:
    return ScriptedModel(messages=iter(()))


@pytest.fixture
async def buddy(settings: Settings, model: ScriptedModel, monkeypatch) -> Buddy:
    monkeypatch.setattr("personal_agent.graph.assistant.build_models", lambda _settings: ModelSetup(models=(model,)))
    services = build_services(settings)
    assistant = await build_assistant(services, build_checkpointer(settings))
    return Buddy(assistant=assistant, services=services, model=model)


@pytest.fixture
def owner(buddy: Buddy) -> UserContext:
    return buddy.user(OWNER_ID)
