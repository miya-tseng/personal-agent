import asyncio
import logging
from dataclasses import dataclass, field

from google.api_core.exceptions import GoogleAPIError
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

from personal_agent.context import UserContext
from personal_agent.graph.briefing import BriefingGraph, BriefingNodes, build_briefing_graph
from personal_agent.graph.chat import ChatGraph, build_chat_graph
from personal_agent.graph.chat_nodes import ChatNodes
from personal_agent.graph.confirmation import confirmation_message, is_approval, pending_action_requests
from personal_agent.graph.models import build_models
from personal_agent.graph.prompts import build_system_prompt
from personal_agent.graph.state import BriefingInput, BriefingState, ChatState, TurnContext, TurnInput
from personal_agent.services import Services
from personal_agent.tools.accounts import build_account_tools
from personal_agent.tools.expenses import build_expense_tools
from personal_agent.tools.gmail import build_gmail_tools
from personal_agent.tools.google_calendar import build_calendar_tools
from personal_agent.tools.knowledge import build_knowledge_tools
from personal_agent.tools.mcp import load_mcp_toolset
from personal_agent.tools.notes import build_note_tools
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


@dataclass(frozen=True)
class Reply:
    text: str
    schedule: list[dict] = field(default_factory=list)
    awaiting_confirmation: bool = False


def _common_tools(services: Services) -> list[BaseTool]:
    settings = services.settings
    return [
        *build_account_tools(services),
        *build_calendar_tools(services),
        *build_gmail_tools(services),
        *build_note_tools(services),
        *build_expense_tools(services),
        *build_weather_tools(settings),
        *build_skill_tools(settings.skills_dir),
    ]


async def build_assistant(services: Services, checkpointer: BaseCheckpointSaver) -> Assistant:
    settings = services.settings
    models = build_models(settings)
    mcp_toolset = await load_mcp_toolset(settings.mcp_config_file)
    chat_nodes = ChatNodes(
        services=services,
        models=models,
        common_tools=_common_tools(services),
        owner_only_tools=[*build_knowledge_tools(settings), *mcp_toolset.tools],
        owner_prompt=build_system_prompt(settings, include_owner_only=True),
        guest_prompt=build_system_prompt(settings, include_owner_only=False),
        extra_confirmation_actions=frozenset(mcp_toolset.tools_requiring_confirmation),
    )
    return Assistant(
        chat=build_chat_graph(chat_nodes, checkpointer),
        briefing=build_briefing_graph(BriefingNodes(services, models.plain())),
        checkpointer=checkpointer,
        services=services,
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


async def ask(
    assistant: Assistant,
    user: UserContext,
    text: str,
    image: bytes | None = None,
    image_mime_type: str = "image/jpeg",
) -> Reply:
    context = TurnContext(
        user_id=user.user_id,
        is_owner=user.is_owner,
        text=text,
        image=image,
        image_mime_type=image_mime_type,
    )
    config = _thread_config(user.user_id)
    if await has_pending_action(assistant, user.user_id):
        approved = image is None and is_approval(text)
        decision = Command(resume={"approved": approved, "reply": text or IMAGE_ONLY_REPLY})
        await assistant.chat.ainvoke(decision, config=config, context=context)
    else:
        await assistant.chat.ainvoke(TurnInput(), config=config, context=context)
    await _keep_latest_checkpoint(assistant, user.user_id)

    snapshot = await assistant.chat.aget_state(config)
    if snapshot.interrupts:
        message = await asyncio.to_thread(confirmation_message, assistant.services, user.user_id, snapshot.interrupts)
        return Reply(text=message, awaiting_confirmation=True)
    state = ChatState.model_validate(snapshot.values)
    return Reply(text=state.answer or ("" if state.schedule else EMPTY_REPLY), schedule=state.schedule)


async def daily_briefing(assistant: Assistant, user: UserContext) -> Reply:
    result = BriefingState.model_validate(await assistant.briefing.ainvoke(BriefingInput(), context=user))
    reply = Reply(text=result.briefing, schedule=[result.schedule] if result.schedule else [])
    if reply.text and not await has_pending_action(assistant, user.user_id):
        await assistant.chat.aupdate_state(
            _thread_config(user.user_id), {"messages": [AIMessage(content=reply.text)]}, as_node="agent"
        )
    return reply
