from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

import personal_agent.graph.briefing as briefing
import personal_agent.tools.places as places
import personal_agent.tools.weather as weather
from personal_agent.context import UserContext
from personal_agent.graph.models import ModelSetup
from personal_agent.graph.state import BriefingInput
from personal_agent.tools.places import Place, load_user_places
from personal_agent.tools.weather import PeriodWeather, WeatherSlot, summarize_period
from tests.conftest import Buddy
from tests.environment import FRIEND_ID, OWNER_ID

ZONE = ZoneInfo("Asia/Taipei")
PLACES = {
    "中和": Place("新北市中和區", 24.99, 121.48, "TW", "新北市", "中和區"),
    "信義區": Place("臺北市信義區", 25.03, 121.56, "TW", "臺北市", "信義區"),
    "板橋": Place("新北市板橋區", 25.01, 121.46, "TW", "新北市", "板橋區"),
    "台中高鐵站": Place("臺中市烏日區", 24.11, 120.61, "TW", "臺中市", "烏日區"),
    "台北": Place("臺北市中正區", 25.04, 121.51, "TW", "臺北市", "中正區"),
}
EVENTS = [
    {"event_id": "1", "title": "拜訪客戶", "start_date": "2026-12-07", "end_date": "2026-12-07", "start_time": "14:00", "end_time": "15:30", "all_day": False, "location": "台中高鐵站", "calendar_name": "", "color": ""},
    {"event_id": "2", "title": "線上會議", "start_date": "2026-12-07", "end_date": "2026-12-07", "start_time": "10:00", "end_time": "11:00", "all_day": False, "location": "https://meet.google.com/abc", "calendar_name": "", "color": ""},
    {"event_id": "3", "title": "生日", "start_date": "2026-12-07", "end_date": "2026-12-07", "start_time": "", "end_time": "", "all_day": True, "location": "台北", "calendar_name": "", "color": ""},
]


@pytest.fixture
def fake_places(monkeypatch) -> None:
    def resolve(_settings, text):
        return PLACES.get(text.strip())

    monkeypatch.setattr("personal_agent.tools.places.resolve_place", resolve)
    monkeypatch.setattr("personal_agent.graph.briefing.resolve_place", resolve)
    monkeypatch.setattr("personal_agent.tools.weather.resolve_place", resolve)


@pytest.fixture
def weather_calls(monkeypatch) -> list[tuple[str, str, str]]:
    calls: list[tuple[str, str, str]] = []

    def period(_settings, place, start, end):
        calls.append((place.label, f"{start:%H:%M}", f"{end:%H:%M}"))
        rainy = place.district == "烏日區"
        return PeriodWeather("陣雨" if rainy else "多雲", 70 if rainy else 10, 20, 24, "test")

    monkeypatch.setattr("personal_agent.graph.briefing.period_weather", period)
    monkeypatch.setattr("personal_agent.graph.briefing.fetch_events", lambda *_args: (["14:00 拜訪客戶"], []))
    monkeypatch.setattr("personal_agent.graph.briefing.build_schedule_artifact", lambda *_args: {"start_date": "2026-12-07", "end_date": "2026-12-07", "events": EVENTS})
    return calls


def call_tool(buddy: Buddy, name: str, user_id: str, **kwargs) -> str:
    return buddy.tool(name, user_id)(**kwargs)


async def run_briefing(buddy: Buddy, user_id: str, day: date) -> str:
    class FixedDay(briefing.BriefingNodes):
        def _today(self) -> date:
            return day

    graph = briefing.build_briefing_graph(FixedDay(buddy.services, ModelSetup(models=(buddy.model,)).plain()))
    await graph.ainvoke(BriefingInput(), context=UserContext(user_id=user_id, is_owner=True))
    return buddy.model.seen[-1]


async def test_each_user_keeps_their_own_places(buddy: Buddy, fake_places):
    confirmation = call_tool(buddy, "set_home_place", OWNER_ID, place="中和")
    call_tool(buddy, "set_work_place", OWNER_ID, place="信義區")
    call_tool(buddy, "set_home_place", FRIEND_ID, place="板橋")
    owner_places = load_user_places(buddy.services, OWNER_ID)
    friend_places = load_user_places(buddy.services, FRIEND_ID)
    assert "新北市中和區" in confirmation
    assert owner_places.home is not None and owner_places.home.district == "中和區"
    assert owner_places.work is not None and owner_places.work.district == "信義區"
    assert friend_places.home is not None and friend_places.home.district == "板橋區"
    assert friend_places.work is None


async def test_work_days_are_saved_per_user(buddy: Buddy, fake_places):
    reply = call_tool(buddy, "set_work_days", OWNER_ID, remote_days=[3])
    assert "週三" in reply
    assert load_user_places(buddy.services, OWNER_ID).remote_days == (3,)
    assert load_user_places(buddy.services, FRIEND_ID).remote_days == ()


async def test_unknown_place_is_rejected(buddy: Buddy, fake_places):
    assert "找不到" in call_tool(buddy, "set_home_place", OWNER_ID, place="火星基地")


async def test_briefing_checks_home_work_events_and_evening(buddy: Buddy, fake_places, weather_calls):
    call_tool(buddy, "set_home_place", OWNER_ID, place="中和")
    call_tool(buddy, "set_work_place", OWNER_ID, place="信義區")
    prompt = await run_briefing(buddy, OWNER_ID, date(2026, 12, 7))
    assert [label for label, _, _ in weather_calls] == ["新北市中和區", "臺北市信義區", "臺中市烏日區", "新北市中和區"]
    assert ("臺中市烏日區", "14:00", "15:30") in weather_calls
    assert "建議帶傘" in prompt and "臺中市烏日區" in prompt


async def test_briefing_skips_work_on_remote_day(buddy: Buddy, fake_places, weather_calls):
    call_tool(buddy, "set_home_place", OWNER_ID, place="中和")
    call_tool(buddy, "set_work_place", OWNER_ID, place="信義區")
    call_tool(buddy, "set_work_days", OWNER_ID, remote_days=[3])
    await run_briefing(buddy, OWNER_ID, date(2026, 12, 9))
    assert "臺北市信義區" not in [label for label, _, _ in weather_calls]


def test_summarize_period_merges_slots():
    slots = [
        WeatherSlot(datetime(2026, 12, 7, 6, tzinfo=ZONE), datetime(2026, 12, 7, 9, tzinfo=ZONE), "多雲", 20, (18.0, 19.0, 20.0)),
        WeatherSlot(datetime(2026, 12, 7, 9, tzinfo=ZONE), datetime(2026, 12, 7, 12, tzinfo=ZONE), "陣雨", 60, (21.0, 22.0)),
    ]
    summary = summarize_period(slots, datetime(2026, 12, 7, 7, tzinfo=ZONE), datetime(2026, 12, 7, 10, tzinfo=ZONE), "test")
    assert summary is not None
    assert summary.rain_chance == 60
    assert summary.temperature_low == 18.0 and summary.temperature_high == 22.0
    assert "建議帶傘" in summary.describe()


def test_cwa_district_forecast_is_parsed():
    district = {
        "LocationName": "信義區",
        "WeatherElement": [
            {"ElementName": "溫度", "Time": [{"DataTime": "2026-12-07T06:00:00+08:00", "ElementValue": {"Temperature": "18"}}, {"DataTime": "2026-12-07T07:00:00+08:00", "ElementValue": {"Temperature": "19"}}]},
            {"ElementName": "3小時降雨機率", "Time": [{"StartTime": "2026-12-07T06:00:00+08:00", "EndTime": "2026-12-07T09:00:00+08:00", "ElementValue": {"ProbabilityOfPrecipitation": "30"}}]},
            {"ElementName": "天氣現象", "Time": [{"StartTime": "2026-12-07T06:00:00+08:00", "EndTime": "2026-12-07T09:00:00+08:00", "ElementValue": {"Weather": "多雲", "WeatherCode": "04"}}]},
        ],
    }
    [slot] = weather._cwa_slots(district)
    assert slot.weather == "多雲" and slot.rain_chance == 30 and slot.temperatures == (18.0, 19.0)


def test_virtual_meeting_locations_are_ignored():
    assert places.is_virtual_location("https://meet.google.com/abc")
    assert places.is_virtual_location("Zoom 線上會議")
    assert not places.is_virtual_location("信義威秀")
