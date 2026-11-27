import asyncio
from datetime import date, datetime
from zoneinfo import ZoneInfo

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from personal_agent.accounts.google_auth import GoogleNotAuthorizedError
from personal_agent.context import UserContext
from personal_agent.graph.chat_nodes import WEEKDAY_NAMES
from personal_agent.graph.models import ChatRunnable
from personal_agent.graph.prompts import BRIEFING_PROMPT
from personal_agent.graph.state import BriefingInput, BriefingState
from personal_agent.services import Services
from personal_agent.tools.accounts import home_city
from personal_agent.tools.google_calendar import build_schedule_artifact, fetch_events
from personal_agent.tools.weather import weather_report

NO_DATA = "（沒有資料）"
WEATHER_FORECAST_DAYS = 1

BriefingGraph = CompiledStateGraph[BriefingState, UserContext, BriefingInput, BriefingState]


class BriefingNodes:
    def __init__(self, services: Services, model: ChatRunnable):
        self._services = services
        self._model = model

    def _today(self) -> date:
        return datetime.now(ZoneInfo(self._services.settings.timezone)).date()

    async def fetch_calendar(self, _state: BriefingState, runtime: Runtime[UserContext]) -> dict:
        today = self._today()
        user_id = runtime.context.user_id
        try:
            lines, entries = await asyncio.to_thread(fetch_events, self._services, user_id, today, today)
        except GoogleNotAuthorizedError:
            return {"calendar": NO_DATA, "schedule": None}
        return {"calendar": "\n".join(lines) or "今天沒有行程", "schedule": build_schedule_artifact(today, today, entries)}

    async def fetch_todos(self, _state: BriefingState, runtime: Runtime[UserContext]) -> dict:
        today = self._today().isoformat()
        notes = await asyncio.to_thread(self._services.storage.notes.list, runtime.context.user_id)
        due = [
            f"・{note.content}（期限 {note.due_date}）"
            for note in notes
            if note.kind == "todo" and not note.done and note.due_date and note.due_date <= today
        ]
        return {"todos": "\n".join(due) or NO_DATA}

    async def fetch_weather(self, _state: BriefingState, runtime: Runtime[UserContext]) -> dict:
        city = await asyncio.to_thread(home_city, self._services, runtime.context.user_id)
        report = await asyncio.to_thread(weather_report, self._services.settings, city, WEATHER_FORECAST_DAYS)
        return {"weather": report}

    async def compose(self, state: BriefingState) -> dict:
        today = self._today()
        prompt = BRIEFING_PROMPT.format(
            today=today.isoformat(),
            weekday=WEEKDAY_NAMES[today.weekday()],
            calendar=state.calendar or NO_DATA,
            todos=state.todos or NO_DATA,
            weather=state.weather or NO_DATA,
        )
        response = await self._model.ainvoke(prompt)
        return {"briefing": response.text.strip()}


def build_briefing_graph(nodes: BriefingNodes) -> BriefingGraph:
    graph = StateGraph[BriefingState, UserContext, BriefingInput, BriefingState](
        BriefingState, context_schema=UserContext, input_schema=BriefingInput
    )

    graph.add_node("fetch_calendar", nodes.fetch_calendar)
    graph.add_node("fetch_todos", nodes.fetch_todos)
    graph.add_node("fetch_weather", nodes.fetch_weather)
    graph.add_node("compose", nodes.compose)

    for fetch in ("fetch_calendar", "fetch_todos", "fetch_weather"):
        graph.add_edge(START, fetch)
    graph.add_edge(["fetch_calendar", "fetch_todos", "fetch_weather"], "compose")
    graph.add_edge("compose", END)

    return graph.compile(name="buddy-briefing")
