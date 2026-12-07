import asyncio
import logging
from dataclasses import dataclass, field

from google.api_core.exceptions import GoogleAPIError
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

from personal_agent.context import UserContext
from personal_agent.graph.briefing import BriefingGraph, BriefingNodes, build_briefing_graph
from personal_agent.graph.chat import ChatGraph, build_chat_graph
from personal_agent.graph.chat_nodes import ChatNodes
from personal_agent.graph.confirmation import confirmation_message, is_approval, pending_action_requests
from personal_agent.graph.models import ModelSetup, build_models
from personal_agent.graph.onboarding import CONNECTED, STEP_GOOGLE, Onboarding, OnboardingPrompt
from personal_agent.graph.prompts import build_system_prompt
from personal_agent.graph.state import BriefingInput, BriefingState, ChatState, TurnContext, TurnInput
from personal_agent.services import Services
from personal_agent.tools.accounts import build_account_tools
from personal_agent.tools.expenses import build_expense_tools
from personal_agent.tools.gmail import build_gmail_tools
from personal_agent.tools.google_calendar import build_calendar_tools
from personal_agent.tools.knowledge import build_knowledge_tools
from personal_agent.tools.mcp import McpToolset, load_mcp_toolset
from personal_agent.tools.notes import build_note_tools
from personal_agent.tools.places import build_place_tools
from personal_agent.tools.skills import build_skill_tools
from personal_agent.tools.weather import build_weather_tools

logger = logging.getLogger(__name__)

EMPTY_REPLY = "（我這次沒有產生回覆，可以再問一次嗎？）"
IMAGE_ONLY_REPLY = "（使用者傳了一張圖片）"


@dataclass(frozen=True)
class Assistant:
    chat: ChatGraph
    briefing: BriefingGraph
    checkpointer: BaseCheckpointSaver
    services: Services
    onboarding: Onboarding


@dataclass(frozen=True)
class Reply:
    text: str
    schedule: list[dict] = field(default_factory=list)
    awaiting_confirmation: bool = False
    suggestions: list[str] = field(default_factory=list)


def _common_tools(services: Services) -> list[BaseTool]:
    settings = services.settings
    return [
        *build_account_tools(services),
        *build_calendar_tools(services),
        *build_gmail_tools(services),
        *build_note_tools(services),
        *build_expense_tools(services),
        *build_place_tools(services),
        *build_weather_tools(services),
        *build_skill_tools(settings.skills_dir),
    ]


def build_chat_nodes(services: Services, models: ModelSetup, mcp_toolset: McpToolset, onboarding: Onboarding) -> ChatNodes:
    settings = services.settings
    return ChatNodes(
        services=services,
        models=models,
        onboarding=onboarding,
        common_tools=_common_tools(services),
        owner_only_tools=[*build_knowledge_tools(settings), *mcp_toolset.tools],
        owner_prompt=build_system_prompt(settings, include_owner_only=True),
        guest_prompt=build_system_prompt(settings, include_owner_only=False),
        extra_confirmation_actions=frozenset(mcp_toolset.tools_requiring_confirmation),
    )


async def build_assistant(services: Services, checkpointer: BaseCheckpointSaver) -> Assistant:
    models = build_models(services.settings)
    mcp_toolset = await load_mcp_toolset(services.settings.mcp_config_file)
    onboarding = Onboarding(services)
    return Assistant(
        chat=build_chat_graph(build_chat_nodes(services, models, mcp_toolset, onboarding), checkpointer),
        briefing=build_briefing_graph(BriefingNodes(services, models.plain())),
        checkpointer=checkpointer,
        services=services,
        onboarding=onboarding,
    )


def thread_id_for(user_id: str) -> str:
    return f"line-{user_id}"


def _thread_config(user_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id_for(user_id)}}


async def _pending_actions(assistant: Assistant, user_id: str) -> list[dict]:
    snapshot = await assistant.chat.aget_state(_thread_config(user_id))
    return pending_action_requests(snapshot.interrupts)


async def has_pending_action(assistant: Assistant, user_id: str) -> bool:
    return bool(await _pending_actions(assistant, user_id))


async def reset_conversation(assistant: Assistant, user_id: str) -> None:
    await assistant.checkpointer.adelete_thread(thread_id_for(user_id))


async def _keep_latest_checkpoint(assistant: Assistant, user_id: str) -> None:
    try:
        await assistant.checkpointer.aprune([thread_id_for(user_id)], strategy="keep_latest")
    except NotImplementedError:
        return
    except GoogleAPIError as error:
        logger.warning("Failed to prune old checkpoints: %r", error)


@dataclass(frozen=True)
class TurnStart:
    checkpoint_id: str | None


async def begin_turn(assistant: Assistant, user_id: str) -> TurnStart:
    snapshot = await assistant.chat.aget_state(_thread_config(user_id))
    return TurnStart(checkpoint_id=snapshot.config.get("configurable", {}).get("checkpoint_id"))


async def _start_config(assistant: Assistant, user_id: str, start: TurnStart | None) -> RunnableConfig:
    config = _thread_config(user_id)
    if start is None:
        return config
    if start.checkpoint_id is None:
        latest = await assistant.chat.aget_state(config)
        if latest.values:
            await assistant.checkpointer.adelete_thread(thread_id_for(user_id))
        return config
    return {"configurable": {**config["configurable"], "checkpoint_id": start.checkpoint_id}}


async def ask(
    assistant: Assistant,
    user: UserContext,
    text: str,
    image: bytes | None = None,
    image_mime_type: str = "image/jpeg",
    start: TurnStart | None = None,
) -> Reply:
    context = TurnContext(user_id=user.user_id, is_owner=user.is_owner, image=image, image_mime_type=image_mime_type)
    run_config = await _start_config(assistant, user.user_id, start)
    starting_state = await assistant.chat.aget_state(run_config)
    if pending_action_requests(starting_state.interrupts):
        approved = image is None and is_approval(text)
        decision = Command(resume={"approved": approved, "reply": text or IMAGE_ONLY_REPLY})
        await assistant.chat.ainvoke(decision, config=run_config, context=context)
    else:
        await assistant.chat.ainvoke(TurnInput(messages=[HumanMessage(content=text)]), config=run_config, context=context)
    await _keep_latest_checkpoint(assistant, user.user_id)

    snapshot = await assistant.chat.aget_state(_thread_config(user.user_id))
    if snapshot.interrupts:
        message = await asyncio.to_thread(confirmation_message, assistant.services, user.user_id, snapshot.interrupts)
        return Reply(text=message, awaiting_confirmation=True)
    state = ChatState.model_validate(snapshot.values)
    return Reply(
        text=state.answer or ("" if state.schedule else EMPTY_REPLY),
        schedule=state.schedule,
        suggestions=state.suggestions,
    )


async def _record_assistant_message(assistant: Assistant, user_id: str, text: str, as_node: str) -> None:
    if text and not await has_pending_action(assistant, user_id):
        await assistant.chat.aupdate_state(_thread_config(user_id), {"messages": [AIMessage(content=text)]}, as_node=as_node)


def _prompt_reply(prompt: OnboardingPrompt) -> Reply:
    return Reply(text=prompt.text, suggestions=list(prompt.suggestions))


async def welcome(assistant: Assistant, user: UserContext) -> Reply:
    prompt = await asyncio.to_thread(assistant.onboarding.start, user.user_id)
    await _record_assistant_message(assistant, user.user_id, prompt.text, as_node="onboarding")
    return _prompt_reply(prompt)


async def after_account_linked(assistant: Assistant, user: UserContext) -> Reply | None:
    if await asyncio.to_thread(assistant.onboarding.current_step, user.user_id) != STEP_GOOGLE:
        return None
    prompt = await asyncio.to_thread(assistant.onboarding.answer, user.user_id, CONNECTED)
    await _record_assistant_message(assistant, user.user_id, prompt.text, as_node="onboarding")
    return _prompt_reply(prompt)


async def daily_briefing(assistant: Assistant, user: UserContext) -> Reply:
    result = BriefingState.model_validate(await assistant.briefing.ainvoke(BriefingInput(), context=user))
    reply = Reply(text=result.briefing, schedule=[result.schedule] if result.schedule else [])
    await _record_assistant_message(assistant, user.user_id, reply.text, as_node="agent")
    return reply
