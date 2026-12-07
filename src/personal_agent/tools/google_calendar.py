from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from googleapiclient.errors import HttpError
from langchain.tools import ToolRuntime, tool
from langchain_core.tools import BaseTool

from personal_agent.context import UserContext
from personal_agent.accounts.google_auth import (
    CALENDAR_READ_SCOPE,
    CALENDAR_WRITE_EVENTS_SCOPE,
    GoogleNotAuthorizedError,
    google_service,
)
from personal_agent.services import Services

MAX_RANGE_DAYS = 62
DEFAULT_EVENT_MINUTES = 60
WEEKDAY_NAMES = ["一", "二", "三", "四", "五", "六", "日"]
DATETIME_FORMAT = "%Y-%m-%d %H:%M"


def _calendar_service(services: Services, user_id: str):
    return google_service(services.accounts, user_id, "calendar", "v3", [CALENDAR_READ_SCOPE])


def _writable_service(services: Services, user_id: str):
    return google_service(services.accounts, user_id, "calendar", "v3", [CALENDAR_WRITE_EVENTS_SCOPE])


def _event_period_label(event: dict, zone: ZoneInfo) -> str:
    start, end = event["start"], event["end"]
    if "dateTime" in start:
        start_at = datetime.fromisoformat(start["dateTime"]).astimezone(zone)
        end_at = datetime.fromisoformat(end["dateTime"]).astimezone(zone)
        if end_at.date() == start_at.date():
            return f"{start_at:%m/%d}（{WEEKDAY_NAMES[start_at.weekday()]}） {start_at:%H:%M}–{end_at:%H:%M}"
        return f"{start_at:%m/%d}（{WEEKDAY_NAMES[start_at.weekday()]}） {start_at:%H:%M} – {end_at:%m/%d} {end_at:%H:%M}"
    start_day = date.fromisoformat(start["date"])
    last_day = date.fromisoformat(end["date"]) - timedelta(days=1)
    if last_day <= start_day:
        return f"{start_day:%m/%d}（{WEEKDAY_NAMES[start_day.weekday()]}） 整天"
    return f"{start_day:%m/%d} – {last_day:%m/%d} 整天"


DEFAULT_CALENDAR_COLOR = "#3E7CC9"


@dataclass(frozen=True)
class ScheduleEntry:
    event_id: str
    title: str
    start_date: str
    end_date: str
    start_time: str
    end_time: str
    all_day: bool
    location: str
    calendar_name: str
    color: str


def _schedule_entry(event: dict, calendar: dict, zone: ZoneInfo) -> ScheduleEntry:
    start, end = event["start"], event["end"]
    common = {
        "event_id": event["id"],
        "title": event.get("summary", "(無標題)"),
        "location": event.get("location", ""),
        "calendar_name": calendar.get("summary", calendar["id"]),
        "color": calendar.get("backgroundColor") or DEFAULT_CALENDAR_COLOR,
    }
    if "dateTime" in start:
        start_at = datetime.fromisoformat(start["dateTime"]).astimezone(zone)
        end_at = datetime.fromisoformat(end["dateTime"]).astimezone(zone)
        return ScheduleEntry(
            start_date=start_at.date().isoformat(),
            end_date=end_at.date().isoformat(),
            start_time=f"{start_at:%H:%M}",
            end_time=f"{end_at:%H:%M}",
            all_day=False,
            **common,
        )
    last_day = date.fromisoformat(end["date"]) - timedelta(days=1)
    return ScheduleEntry(
        start_date=start["date"],
        end_date=max(last_day, date.fromisoformat(start["date"])).isoformat(),
        start_time="",
        end_time="",
        all_day=True,
        **common,
    )


def _format_event(event: dict, calendar_id: str, calendar_name: str, zone: ZoneInfo) -> str:
    parts = [_event_period_label(event, zone), event.get("summary", "(無標題)"), f"[{calendar_name}]"]
    if event.get("location"):
        parts.append(f"地點：{event['location']}")
    if event.get("description"):
        parts.append(f"備註：{event['description'][:200]}")
    parts.append(f"event_id={event['id']} calendar_id={calendar_id}")
    return " | ".join(str(part) for part in parts)


def _list_raw_events(service, calendar_id: str, time_min: str, time_max: str, timezone: str) -> list[dict]:
    response = (
        service.events()
        .list(
            calendarId=calendar_id,
            timeMin=time_min,
            timeMax=time_max,
            singleEvents=True,
            orderBy="startTime",
            timeZone=timezone,
        )
        .execute()
    )
    return response.get("items", [])


def _visible_calendars(service) -> list[dict]:
    return [calendar for calendar in service.calendarList().list().execute().get("items", []) if calendar.get("selected", True)]


def fetch_events(services: Services, user_id: str, start_date: date, end_date: date) -> tuple[list[str], list[ScheduleEntry]]:
    settings = services.settings
    zone = ZoneInfo(settings.timezone)
    service = _calendar_service(services, user_id)
    time_min = datetime.combine(start_date, time.min, zone).isoformat()
    time_max = datetime.combine(end_date + timedelta(days=1), time.min, zone).isoformat()

    sortable_events: list[tuple[str, str, ScheduleEntry]] = []
    for calendar in _visible_calendars(service):
        calendar_name = calendar.get("summary", calendar["id"])
        calendar_id = "primary" if calendar.get("primary") else calendar["id"]
        for event in _list_raw_events(service, calendar["id"], time_min, time_max, settings.timezone):
            sort_key = event["start"].get("dateTime") or event["start"].get("date")
            sortable_events.append(
                (sort_key, _format_event(event, calendar_id, calendar_name, zone), _schedule_entry(event, calendar, zone))
            )
    sortable_events.sort(key=lambda item: item[0])
    return [line for _, line, _ in sortable_events], [entry for _, _, entry in sortable_events]


def build_schedule_artifact(start_date: date, end_date: date, entries: list[ScheduleEntry]) -> dict:
    return {"start_date": start_date.isoformat(), "end_date": end_date.isoformat(), "events": [asdict(entry) for entry in entries]}


def schedule_artifact(services: Services, user_id: str, start_date: date, end_date: date) -> dict:
    _, entries = fetch_events(services, user_id, start_date, end_date)
    return build_schedule_artifact(start_date, end_date, entries)


def describe_existing_event(services: Services, user_id: str, calendar_id: str, event_id: str) -> str:
    zone = ZoneInfo(services.settings.timezone)
    event = _calendar_service(services, user_id).events().get(calendarId=calendar_id, eventId=event_id).execute()
    lines = [f"・標題：{event.get('summary', '(無標題)')}", f"・時間：{_event_period_label(event, zone)}"]
    if event.get("location"):
        lines.append(f"・地點：{event['location']}")
    return "\n".join(lines)


def _busy_periods(service, timezone: str, start_at: datetime, end_at: datetime) -> list[tuple[datetime, datetime]]:
    zone = ZoneInfo(timezone)
    response = (
        service.freebusy()
        .query(
            body={
                "timeMin": start_at.isoformat(),
                "timeMax": end_at.isoformat(),
                "timeZone": timezone,
                "items": [{"id": calendar["id"]} for calendar in _visible_calendars(service)],
            }
        )
        .execute()
    )
    periods = [
        (datetime.fromisoformat(busy["start"]).astimezone(zone), datetime.fromisoformat(busy["end"]).astimezone(zone))
        for calendar in response.get("calendars", {}).values()
        for busy in calendar.get("busy", [])
    ]
    return sorted(periods)


def find_free_slots(
    busy: list[tuple[datetime, datetime]],
    day_start: datetime,
    day_end: datetime,
    minimum_minutes: int,
) -> list[tuple[datetime, datetime]]:
    slots, cursor = [], day_start
    for busy_start, busy_end in busy:
        if busy_end <= cursor or busy_start >= day_end:
            continue
        if (busy_start - cursor).total_seconds() >= minimum_minutes * 60:
            slots.append((cursor, busy_start))
        cursor = max(cursor, busy_end)
    if (day_end - cursor).total_seconds() >= minimum_minutes * 60:
        slots.append((cursor, day_end))
    return slots


def _parse_event_time(value: str) -> datetime | date:
    value = value.strip()
    try:
        return datetime.strptime(value, DATETIME_FORMAT)
    except ValueError:
        return date.fromisoformat(value)


def resolve_event_period(start: str, end: str = "") -> tuple[datetime | date, datetime | date]:
    start_at = _parse_event_time(start)
    if isinstance(start_at, datetime):
        end_at = _parse_event_time(end) if end else start_at + timedelta(minutes=DEFAULT_EVENT_MINUTES)
        if not isinstance(end_at, datetime):
            raise ValueError("開始和結束要同時是日期，或同時是日期加時間。")
    else:
        end_at = _parse_event_time(end) if end else start_at
        if isinstance(end_at, datetime):
            raise ValueError("開始和結束要同時是日期，或同時是日期加時間。")
    if end_at < start_at:
        raise ValueError("結束時間不能早於開始時間。")
    return start_at, end_at


def describe_event_period(start: str, end: str = "") -> str:
    start_at, end_at = resolve_event_period(start, end)
    start_label = f"{start_at:%m/%d}（{WEEKDAY_NAMES[start_at.weekday()]}）"
    if not isinstance(start_at, datetime) or not isinstance(end_at, datetime):
        if end_at == start_at:
            return f"{start_label} 整天"
        return f"{start_label} – {end_at:%m/%d}（{WEEKDAY_NAMES[end_at.weekday()]}） 整天"
    if end_at.date() == start_at.date():
        return f"{start_label} {start_at:%H:%M}–{end_at:%H:%M}"
    return f"{start_label} {start_at:%H:%M} – {end_at:%m/%d}（{WEEKDAY_NAMES[end_at.weekday()]}） {end_at:%H:%M}"


def _event_time_body(
    moment: datetime | date,
    timezone: str,
    is_all_day_end: bool = False,
    clear_other_format: bool = False,
) -> dict:
    if isinstance(moment, datetime):
        body = {"dateTime": moment.isoformat(), "timeZone": timezone}
        return {**body, "date": None} if clear_other_format else body
    body = {"date": (moment + timedelta(days=1) if is_all_day_end else moment).isoformat()}
    return {**body, "dateTime": None, "timeZone": None} if clear_other_format else body


def build_calendar_tools(services: Services) -> list[BaseTool]:
    settings = services.settings

    @tool(response_format="content_and_artifact")
    def list_calendar_events(start_date: str, end_date: str, runtime: ToolRuntime[UserContext]) -> tuple[str, dict | None]:
        """List the user's Google Calendar events between start_date and end_date (inclusive, format YYYY-MM-DD, in the user's timezone)."""
        try:
            start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        except ValueError:
            return "日期格式錯誤，請用 YYYY-MM-DD。", None
        if end < start:
            return "end_date 不能早於 start_date。", None
        if (end - start).days > MAX_RANGE_DAYS:
            return f"一次最多查 {MAX_RANGE_DAYS} 天，請縮小範圍。", None
        try:
            lines, entries = fetch_events(services, runtime.context.user_id, start, end)
        except GoogleNotAuthorizedError as error:
            return error.instructions_with_link(), None
        artifact = build_schedule_artifact(start, end, entries)
        if not lines:
            return f"{start_date} 到 {end_date} 沒有任何行程。", artifact
        return "\n".join(lines), artifact

    @tool
    def create_calendar_event(
        title: str,
        start: str,
        runtime: ToolRuntime[UserContext],
        end: str = "",
        location: str = "",
        description: str = "",
    ) -> str:
        """Create an event on the user's primary Google Calendar. start and end use "YYYY-MM-DD HH:MM" for timed events or "YYYY-MM-DD" for all-day events, in the user's timezone. If end is empty, a timed event lasts 60 minutes and an all-day event lasts one day. The system asks the user to confirm before this runs, so do not ask for confirmation yourself."""
        try:
            start_at, end_at = resolve_event_period(start, end)
        except ValueError as error:
            return f"時間格式有問題：{error}"
        body = {
            "summary": title.strip(),
            "start": _event_time_body(start_at, settings.timezone),
            "end": _event_time_body(end_at, settings.timezone, is_all_day_end=True),
        }
        if location:
            body["location"] = location.strip()
        if description:
            body["description"] = description.strip()
        try:
            created = _writable_service(services, runtime.context.user_id).events().insert(calendarId="primary", body=body).execute()
        except GoogleNotAuthorizedError as error:
            return error.instructions_with_link()
        except HttpError as error:
            return f"Google Calendar 拒絕了這個請求（{error.status_code}），沒有新增成功。"
        return f"已新增：{title.strip()}，{describe_event_period(start, end)}。連結：{created.get('htmlLink', '')}"

    @tool
    def update_calendar_event(
        event_id: str,
        runtime: ToolRuntime[UserContext],
        calendar_id: str = "primary",
        title: str = "",
        start: str = "",
        end: str = "",
        location: str = "",
        description: str = "",
    ) -> str:
        """Change an existing event. Get event_id and calendar_id from list_calendar_events. Only pass the fields that change; when changing the time, pass both start and end in the same format as create_calendar_event. The system asks the user to confirm before this runs."""
        changes: dict = {}
        if title:
            changes["summary"] = title.strip()
        if location:
            changes["location"] = location.strip()
        if description:
            changes["description"] = description.strip()
        if start:
            try:
                start_at, end_at = resolve_event_period(start, end)
            except ValueError as error:
                return f"時間格式有問題：{error}"
            changes["start"] = _event_time_body(start_at, settings.timezone, clear_other_format=True)
            changes["end"] = _event_time_body(end_at, settings.timezone, is_all_day_end=True, clear_other_format=True)
        if not changes:
            return "沒有要修改的內容。"
        try:
            updated = _writable_service(services, runtime.context.user_id).events().patch(calendarId=calendar_id, eventId=event_id, body=changes).execute()
        except GoogleNotAuthorizedError as error:
            return error.instructions_with_link()
        except HttpError as error:
            return f"Google Calendar 拒絕了這個請求（{error.status_code}），沒有修改成功。"
        return f"已更新：{updated.get('summary', '')}，{_event_period_label(updated, ZoneInfo(settings.timezone))}。"

    @tool
    def delete_calendar_event(event_id: str, runtime: ToolRuntime[UserContext], calendar_id: str = "primary") -> str:
        """Delete an existing event. Get event_id and calendar_id from list_calendar_events. The system asks the user to confirm before this runs."""
        try:
            _writable_service(services, runtime.context.user_id).events().delete(calendarId=calendar_id, eventId=event_id).execute()
        except GoogleNotAuthorizedError as error:
            return error.instructions_with_link()
        except HttpError as error:
            return f"Google Calendar 拒絕了這個請求（{error.status_code}），沒有刪除。"
        return "已刪除這個行程。"

    @tool
    def find_free_time(
        start_date: str,
        end_date: str,
        runtime: ToolRuntime[UserContext],
        duration_minutes: int = 60,
        day_start_time: str = "09:00",
        day_end_time: str = "22:00",
    ) -> str:
        """Find free time slots between start_date and end_date (YYYY-MM-DD, inclusive) that are at least duration_minutes long, only between day_start_time and day_end_time (HH:MM) each day. Use it for questions like "when am I free next week evening"."""
        zone = ZoneInfo(settings.timezone)
        try:
            first_day, last_day = date.fromisoformat(start_date), date.fromisoformat(end_date)
            window_start, window_end = time.fromisoformat(day_start_time), time.fromisoformat(day_end_time)
        except ValueError:
            return "日期請用 YYYY-MM-DD，時間請用 HH:MM。"
        if last_day < first_day or (last_day - first_day).days > MAX_RANGE_DAYS:
            return f"日期範圍不正確，最多 {MAX_RANGE_DAYS} 天。"
        range_start = datetime.combine(first_day, window_start, zone)
        range_end = datetime.combine(last_day, window_end, zone)
        try:
            busy = _busy_periods(_calendar_service(services, runtime.context.user_id), settings.timezone, range_start, range_end)
        except GoogleNotAuthorizedError as error:
            return error.instructions_with_link()
        now = datetime.now(zone)
        lines = []
        current_day = first_day
        while current_day <= last_day:
            day_start = max(datetime.combine(current_day, window_start, zone), now)
            day_end = datetime.combine(current_day, window_end, zone)
            if day_start < day_end:
                for slot_start, slot_end in find_free_slots(busy, day_start, day_end, duration_minutes):
                    lines.append(f"{slot_start:%m/%d}（{WEEKDAY_NAMES[slot_start.weekday()]}） {slot_start:%H:%M}–{slot_end:%H:%M}")
            current_day += timedelta(days=1)
        if not lines:
            return "這段期間沒有符合條件的空檔。"
        return "\n".join(lines)

    return [list_calendar_events, create_calendar_event, update_calendar_event, delete_calendar_event, find_free_time]
