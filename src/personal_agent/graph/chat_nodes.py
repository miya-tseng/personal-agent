import asyncio
from collections.abc import Sequence
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, RemoveMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END
from langgraph.prebuilt import ToolNode
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from personal_agent.accounts.google_auth import GoogleNotAuthorizedError
from personal_agent.graph.confirmation import ACTIONS_REQUIRING_CONFIRMATION, action_requests, rejection_note
from personal_agent.graph.models import ModelSetup
from personal_agent.graph.onboarding import REDO_PREFACE, RESTART_COMMANDS, Onboarding
from personal_agent.graph.prompts import (
    IMAGE_SECTION,
    NO_CAPTION,
    SUMMARY_PROMPT,
    SUMMARY_SECTION,
    TIME_NOTE,
)
from personal_agent.graph.shortcuts import schedule_shortcut_range
from personal_agent.graph.state import ChatState, TurnContext
from personal_agent.graph.vision import describe_image
from personal_agent.services import Services
from personal_agent.tools.google_calendar import schedule_artifact

SUMMARY_TRIGGER_MESSAGES = 60
SUMMARY_KEEP_MESSAGES = 20
SUMMARY_MESSAGE_CHARS = 500
SCHEDULE_LISTING_TOOL = "list_calendar_events"
WEEKDAY_NAMES = ["一", "二", "三", "四", "五", "六", "日"]
OWNER_ONLY_MESSAGE = "這個功能只開放給 Buddy 的主人使用。"
SCHEDULE_SHOWN = "（已用卡片顯示 {period} 的行程）"
SCHEDULE_EMPTY = "（已用卡片顯示：{period} 沒有行程）"


class ChatNodes:
    def __init__(
        self,
        services: Services,
        models: ModelSetup,
        onboarding: Onboarding,
        common_tools: Sequence[BaseTool],
        owner_only_tools: Sequence[BaseTool],
        owner_prompt: str,
        guest_prompt: str,
        extra_confirmation_actions: frozenset[str],
    ):
        self._services = services
        self._models = models
        self._onboarding = onboarding
        self._owner_prompt = owner_prompt
        self._guest_prompt = guest_prompt
        self._owner_only_names = frozenset(tool.name for tool in owner_only_tools)
        self._confirmation_actions = ACTIONS_REQUIRING_CONFIRMATION | extra_confirmation_actions
        self._owner_model = models.with_tools([*common_tools, *owner_only_tools])
        self._guest_model = models.with_tools(common_tools)
        self._summary_model = models.lightest
        self.tool_node = ToolNode([*common_tools, *owner_only_tools], awrap_tool_call=self._guard_tool_call)

    def _today(self) -> date:
        return datetime.now(ZoneInfo(self._services.settings.timezone)).date()

    async def route_input(
        self, state: ChatState, runtime: Runtime[TurnContext]
    ) -> Literal["onboarding", "fetch_schedule", "add_user_message", "__end__"]:
        message = _new_user_message(state)
        if message is None:
            return END
        text = message.text.strip()
        shortcut = runtime.context.image is None and schedule_shortcut_range(text, self._today()) is not None
        if text in RESTART_COMMANDS:
            return "onboarding"
        if not shortcut and await asyncio.to_thread(self._needs_onboarding, runtime.context.user_id, len(state.messages)):
            return "onboarding"
        return "fetch_schedule" if shortcut else "add_user_message"

    def _needs_onboarding(self, user_id: str, message_count: int) -> bool:
        if self._onboarding.is_active(user_id):
            return True
        return message_count == 1 and not self._onboarding.has_started(user_id)

    async def onboarding(self, state: ChatState, runtime: Runtime[TurnContext]) -> dict:
        message = _new_user_message(state)
        text = message.text.strip() if message else ""
        user_id = runtime.context.user_id
        if text in RESTART_COMMANDS:
            prompt = await asyncio.to_thread(self._onboarding.start, user_id, REDO_PREFACE, True)
        elif not self._onboarding.is_active(user_id):
            prompt = await asyncio.to_thread(self._onboarding.start, user_id)
        else:
            prompt = await asyncio.to_thread(self._onboarding.answer, user_id, text)
        return {
            "messages": [AIMessage(content=prompt.text)],
            "answer": prompt.text,
            "suggestions": list(prompt.suggestions),
            "schedule": [],
        }

    async def fetch_schedule(self, state: ChatState, runtime: Runtime[TurnContext]) -> dict:
        message = _new_user_message(state)
        date_range = schedule_shortcut_range(message.text, self._today()) if message else None
        if date_range is None:
            return {"schedule": [], "answer": "", "suggestions": []}
        try:
            artifact = await asyncio.to_thread(schedule_artifact, self._services, runtime.context.user_id, *date_range)
        except GoogleNotAuthorizedError:
            return {"schedule": [], "answer": "", "suggestions": []}
        shown = AIMessage(content=_schedule_summary(artifact))
        return {"messages": [shown], "schedule": [artifact], "answer": "", "suggestions": []}

    @staticmethod
    def route_after_schedule(state: ChatState) -> Literal["add_user_message", "__end__"]:
        return END if state.schedule else "add_user_message"

    async def add_user_message(self, state: ChatState, runtime: Runtime[TurnContext]) -> dict:
        context = runtime.context
        message = _new_user_message(state)
        text = message.text if message else ""
        timezone = self._services.settings.timezone
        now = datetime.now(ZoneInfo(timezone))
        time_note = TIME_NOTE.format(now=now, weekday=WEEKDAY_NAMES[now.weekday()], timezone=timezone)
        if context.image is None:
            content = f"{time_note}\n{text}"
        else:
            description = await describe_image(self._models.models, context.image, context.image_mime_type)
            content = f"{time_note}\n{text or NO_CAPTION}" + IMAGE_SECTION.format(description=description)
        rewritten = HumanMessage(content=content, id=message.id) if message else HumanMessage(content=content)
        return {"messages": [rewritten], "schedule": [], "answer": "", "suggestions": []}

    @staticmethod
    def route_after_user_message(state: ChatState) -> Literal["summarize", "agent"]:
        return "summarize" if len(state.messages) > SUMMARY_TRIGGER_MESSAGES else "agent"

    async def summarize(self, state: ChatState) -> dict:
        messages = state.messages
        cut = _summary_cut(messages)
        if cut <= 0:
            return {}
        transcript = "\n".join(_transcript_line(message) for message in messages[:cut])
        if state.summary:
            transcript = f"（先前的筆記）\n{state.summary}\n\n{transcript}"
        summary = await self._summary_model.ainvoke(SUMMARY_PROMPT.format(messages=transcript))
        removals = [RemoveMessage(id=str(message.id)) for message in messages[:cut] if message.id]
        return {"summary": summary.text.strip(), "messages": removals}

    async def agent(self, state: ChatState, runtime: Runtime[TurnContext]) -> dict:
        is_owner = runtime.context.is_owner
        prompt = self._owner_prompt if is_owner else self._guest_prompt
        if state.summary:
            prompt += SUMMARY_SECTION.format(summary=state.summary)
        model = self._owner_model if is_owner else self._guest_model
        response = await model.ainvoke([self._models.system_message(prompt), *state.messages])
        update: dict = {"messages": [response]}
        if not response.tool_calls:
            update["answer"] = response.text.strip()
        return update

    def route_after_agent(self, state: ChatState) -> Literal["confirm", "tools", "__end__"]:
        last = state.messages[-1]
        if not isinstance(last, AIMessage) or not last.tool_calls:
            return END
        if action_requests(last.tool_calls, self._confirmation_actions):
            return "confirm"
        return "tools"

    def confirm(self, state: ChatState) -> Command:
        last = state.messages[-1]
        tool_calls = last.tool_calls if isinstance(last, AIMessage) else []
        decision = interrupt({"action_requests": action_requests(tool_calls, self._confirmation_actions)})
        if decision.get("approved"):
            return Command(goto="tools")
        note = rejection_note(decision.get("reply", ""))
        rejections = [ToolMessage(content=note, tool_call_id=call["id"], name=call["name"]) for call in tool_calls]
        return Command(goto="agent", update={"messages": rejections})

    def collect_schedule(self, state: ChatState) -> dict:
        results = _latest_tool_messages(state.messages)
        if any(message.name in self._confirmation_actions for message in results):
            return {"schedule": []}
        listed = [message.artifact for message in results if message.name == SCHEDULE_LISTING_TOOL and message.artifact]
        return {"schedule": [*state.schedule, *listed]} if listed else {}

    async def _guard_tool_call(self, request: ToolCallRequest, execute):
        context = request.runtime.context
        if request.tool_call["name"] in self._owner_only_names and not getattr(context, "is_owner", False):
            return ToolMessage(content=OWNER_ONLY_MESSAGE, tool_call_id=request.tool_call["id"])
        return await execute(request)


def _new_user_message(state: ChatState) -> HumanMessage | None:
    last = state.messages[-1] if state.messages else None
    return last if isinstance(last, HumanMessage) else None


def _schedule_summary(artifact: dict) -> str:
    period = artifact["start_date"] if artifact["start_date"] == artifact["end_date"] else f"{artifact['start_date']} 到 {artifact['end_date']}"
    events = [f"・{event['start_date']} {event['start_time'] or '整天'} {event['title']}" for event in artifact["events"]]
    return "\n".join([SCHEDULE_SHOWN.format(period=period), *events]) if events else SCHEDULE_EMPTY.format(period=period)


def _summary_cut(messages: list[AnyMessage]) -> int:
    for index in range(len(messages) - 1, 0, -1):
        if isinstance(messages[index], HumanMessage) and len(messages) - index >= SUMMARY_KEEP_MESSAGES:
            return index
    return 0


def _transcript_line(message: AnyMessage) -> str:
    return f"{message.type}: {message.text[:SUMMARY_MESSAGE_CHARS]}"


def _latest_tool_messages(messages: list[AnyMessage]) -> list[ToolMessage]:
    results: list[ToolMessage] = []
    for message in reversed(messages):
        if not isinstance(message, ToolMessage):
            break
        results.append(message)
    return results
