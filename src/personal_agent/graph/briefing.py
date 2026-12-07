import asyncio
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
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
from personal_agent.tools.google_calendar import build_schedule_artifact, fetch_events
from personal_agent.tools.places import Place, UserPlaces, load_user_places, resolve_place
from personal_agent.tools.weather import period_weather

NO_DATA = "（沒有資料）"
MORNING_HOURS = (7, 9)
WORK_HOURS = (9, 18)
EVENING_HOURS = (18, 22)
MINIMUM_EVENT_HOURS = 1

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

    async def load_places(self, _state: BriefingState, runtime: Runtime[UserContext]) -> dict:
        places = await asyncio.to_thread(load_user_places, self._services, runtime.context.user_id)
        return {"places": asdict(places)}

    async def fetch_weather(self, state: BriefingState) -> dict:
        places = _user_places(state.places)
        events = (state.schedule or {}).get("events", [])
        lines = await asyncio.to_thread(self._weather_lines, self._today(), places, events)
        return {"weather": "\n".join(lines) or NO_DATA}

    def _weather_lines(self, today: date, places: UserPlaces, events: list[dict]) -> list[str]:
        zone = ZoneInfo(self._services.settings.timezone)
        lines: list[str] = []

        def at(hour: int) -> datetime:
            return datetime.combine(today, time(hour), zone)

        def add(label: str, spot: Place, period_start: datetime, period_end: datetime) -> None:
            summary = period_weather(self._services.settings, spot, period_start, period_end)
            if summary is not None:
                lines.append(f"・{label} {period_start:%H:%M}–{period_end:%H:%M}：{summary.describe()}")

        if places.home:
            add(f"住家（{places.home.label}）出門前", places.home, at(MORNING_HOURS[0]), at(MORNING_HOURS[1]))
        if places.work and places.commutes_on(today.isoweekday()):
            add(f"公司（{places.work.label}）上班時間", places.work, at(WORK_HOURS[0]), at(WORK_HOURS[1]))
        for event in events:
            if event["all_day"] or not event["location"]:
                continue
            place = resolve_place(self._services.settings, event["location"])
            if place is None:
                continue
            start = datetime.combine(date.fromisoformat(event["start_date"]), time.fromisoformat(event["start_time"]), zone)
            end = datetime.combine(date.fromisoformat(event["end_date"]), time.fromisoformat(event["end_time"]), zone)
            add(f"行程「{event['title']}」（{place.label}）", place, start, max(end, start + timedelta(hours=MINIMUM_EVENT_HOURS)))
        if places.home:
            add(f"住家（{places.home.label}）晚上", places.home, at(EVENING_HOURS[0]), at(EVENING_HOURS[1]))
        return lines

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
    graph.add_node("load_places", nodes.load_places)
    graph.add_node("fetch_weather", nodes.fetch_weather)
    graph.add_node("compose", nodes.compose)

    for first_step in ("fetch_calendar", "fetch_todos", "load_places"):
        graph.add_edge(START, first_step)
    graph.add_edge(["fetch_calendar", "load_places"], "fetch_weather")
    graph.add_edge(["fetch_weather", "fetch_todos"], "compose")
    graph.add_edge("compose", END)

    return graph.compile(name="buddy-briefing")


def _place(value: dict | None) -> Place | None:
    return Place(**value) if value else None


def _user_places(value: dict | None) -> UserPlaces:
    if not value:
        return UserPlaces(home=None, work=None)
    return UserPlaces(
        home=_place(value.get("home")),
        work=_place(value.get("work")),
        work_days=tuple(value.get("work_days", ())),
        remote_days=tuple(value.get("remote_days", ())),
    )
