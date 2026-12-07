import logging
import math
import threading
import time as clock
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
from langchain.tools import ToolRuntime, tool
from langchain_core.tools import BaseTool

from personal_agent.config import Settings
from personal_agent.context import UserContext
from personal_agent.services import Services
from personal_agent.tools.places import Place, load_user_places, resolve_place

logger = logging.getLogger(__name__)

CWA_DATASET_URL = "https://cwaopendata.s3.ap-northeast-1.amazonaws.com/Forecast/F-D0047-{dataset}.json"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
REQUEST_TIMEOUT_SECONDS = 15
CWA_CACHE_SECONDS = 30 * 60
SLOT_HOURS = 3
MAX_FORECAST_DAYS = 7
CWA_TEMPERATURE = "溫度"
CWA_RAIN_CHANCE = "3小時降雨機率"
CWA_WEATHER = "天氣現象"
CWA_THREE_DAY_DATASETS = {
    "宜蘭縣": "001", "桃園市": "005", "新竹縣": "009", "苗栗縣": "013", "彰化縣": "017", "南投縣": "021",
    "雲林縣": "025", "嘉義縣": "029", "屏東縣": "033", "臺東縣": "037", "花蓮縣": "041", "澎湖縣": "045",
    "基隆市": "049", "新竹市": "053", "嘉義市": "057", "臺北市": "061", "高雄市": "065", "新北市": "069",
    "臺中市": "073", "臺南市": "077", "連江縣": "081", "金門縣": "085",
}
WEATHER_CODE_LABELS = {
    0: "晴", 1: "大致晴朗", 2: "多雲", 3: "陰", 45: "霧", 48: "霧", 51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "凍雨", 67: "凍雨", 71: "小雪", 73: "中雪", 75: "大雪",
    80: "陣雨", 81: "陣雨", 82: "強陣雨", 95: "雷雨", 96: "雷雨伴冰雹", 99: "雷雨伴冰雹",
}
RAIN_REMINDER_PERCENT = 50


@dataclass(frozen=True)
class WeatherSlot:
    start: datetime
    end: datetime
    weather: str
    rain_chance: int | None
    temperatures: tuple[float, ...]


@dataclass(frozen=True)
class PeriodWeather:
    weather: str
    rain_chance: int | None
    temperature_low: float | None
    temperature_high: float | None
    source: str

    def describe(self) -> str:
        parts = [self.weather]
        if self.temperature_low is not None and self.temperature_high is not None:
            low, high = round(self.temperature_low), round(self.temperature_high)
            parts.append(f"{low}°C" if low == high else f"{low}–{high}°C")
        if self.rain_chance is not None:
            parts.append(f"降雨機率 {self.rain_chance}%")
        text = "，".join(parts)
        if self.rain_chance is not None and self.rain_chance >= RAIN_REMINDER_PERCENT:
            text += "（建議帶傘）"
        return text


_cwa_cache: dict[str, tuple[float, dict]] = {}
_cwa_lock = threading.Lock()


def _cwa_locations(dataset: str) -> dict:
    now = clock.monotonic()
    with _cwa_lock:
        cached = _cwa_cache.get(dataset)
        if cached and now - cached[0] < CWA_CACHE_SECONDS:
            return cached[1]
    response = httpx.get(CWA_DATASET_URL.format(dataset=dataset), timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    locations = response.json()["cwaopendata"]["Dataset"]["Locations"]
    with _cwa_lock:
        _cwa_cache[dataset] = (now, locations)
    return locations


def _distance(latitude: float, longitude: float, location: dict) -> float:
    return math.hypot(float(location["Latitude"]) - latitude, float(location["Longitude"]) - longitude)


def _cwa_district(place: Place) -> dict | None:
    dataset = CWA_THREE_DAY_DATASETS.get(place.county)
    if dataset is None:
        return None
    districts = _cwa_locations(dataset)["Location"]
    for candidate in districts:
        if candidate["LocationName"] == place.district:
            return candidate
    return min(districts, key=lambda location: _distance(place.latitude, place.longitude, location), default=None)


def _percent(value: object) -> int | None:
    return int(value) if isinstance(value, str) and value.isdigit() else None


def _first_value(element_value: dict) -> str:
    return next(iter(element_value.values()), "")


def _cwa_slots(district: dict) -> list[WeatherSlot]:
    elements = {element["ElementName"]: element["Time"] for element in district["WeatherElement"]}
    temperatures = [
        (datetime.fromisoformat(entry["DataTime"]), float(_first_value(entry["ElementValue"])))
        for entry in elements.get(CWA_TEMPERATURE, [])
    ]
    rain = {entry["StartTime"]: _percent(entry["ElementValue"].get("ProbabilityOfPrecipitation")) for entry in elements.get(CWA_RAIN_CHANCE, [])}
    slots = []
    for entry in elements.get(CWA_WEATHER, []):
        start, end = datetime.fromisoformat(entry["StartTime"]), datetime.fromisoformat(entry["EndTime"])
        slots.append(
            WeatherSlot(
                start=start,
                end=end,
                weather=entry["ElementValue"].get("Weather", ""),
                rain_chance=rain.get(entry["StartTime"]),
                temperatures=tuple(value for moment, value in temperatures if start <= moment < end),
            )
        )
    return slots


def _open_meteo_slots(settings: Settings, place: Place, first_day: date, last_day: date) -> list[WeatherSlot]:
    response = httpx.get(
        OPEN_METEO_URL,
        params={
            "latitude": place.latitude,
            "longitude": place.longitude,
            "timezone": settings.timezone,
            "start_date": first_day.isoformat(),
            "end_date": last_day.isoformat(),
            "hourly": "temperature_2m,precipitation_probability,weather_code",
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    hourly = response.json()["hourly"]
    zone = ZoneInfo(settings.timezone)
    hours = [datetime.fromisoformat(moment).replace(tzinfo=zone) for moment in hourly["time"]]
    slots = []
    for index in range(0, len(hours), SLOT_HOURS):
        window = range(index, min(index + SLOT_HOURS, len(hours)))
        codes = [hourly["weather_code"][i] for i in window if hourly["weather_code"][i] is not None]
        chances: list[int] = [int(hourly["precipitation_probability"][i]) for i in window if hourly["precipitation_probability"][i] is not None]
        slots.append(
            WeatherSlot(
                start=hours[window.start],
                end=hours[window.start] + timedelta(hours=SLOT_HOURS),
                weather=WEATHER_CODE_LABELS.get(Counter(codes).most_common(1)[0][0], "未知") if codes else "未知",
                rain_chance=max(chances) if chances else None,
                temperatures=tuple(hourly["temperature_2m"][i] for i in window if hourly["temperature_2m"][i] is not None),
            )
        )
    return slots


def forecast_slots(settings: Settings, place: Place, first_day: date, last_day: date) -> tuple[list[WeatherSlot], str]:
    zone = ZoneInfo(settings.timezone)
    range_start = datetime.combine(first_day, time.min, zone)
    range_end = datetime.combine(last_day + timedelta(days=1), time.min, zone)
    if place.in_taiwan:
        try:
            district = _cwa_district(place)
            if district is not None:
                slots = [slot for slot in _cwa_slots(district) if slot.end > range_start and slot.start < range_end]
                covered_until = max((slot.end for slot in slots), default=range_start)
                if slots and covered_until >= range_end:
                    return slots, "中央氣象署"
        except (httpx.HTTPError, KeyError, ValueError) as error:
            logger.warning("CWA forecast unavailable, falling back to Open-Meteo: %r", error)
    return _open_meteo_slots(settings, place, first_day, last_day), "Open-Meteo"


def summarize_period(slots: list[WeatherSlot], start: datetime, end: datetime, source: str) -> PeriodWeather | None:
    overlapping = [slot for slot in slots if slot.end > start and slot.start < end]
    if not overlapping:
        return None
    temperatures = [value for slot in overlapping for value in slot.temperatures]
    chances = [slot.rain_chance for slot in overlapping if slot.rain_chance is not None]
    weather = Counter(slot.weather for slot in overlapping if slot.weather).most_common(1)
    return PeriodWeather(
        weather=weather[0][0] if weather else "未知",
        rain_chance=max(chances) if chances else None,
        temperature_low=min(temperatures) if temperatures else None,
        temperature_high=max(temperatures) if temperatures else None,
        source=source,
    )


def period_weather(settings: Settings, place: Place, start: datetime, end: datetime) -> PeriodWeather | None:
    slots, source = forecast_slots(settings, place, start.date(), (end - timedelta(seconds=1)).date())
    return summarize_period(slots, start, end, source)


def _day_report(settings: Settings, place: Place, day: date) -> str:
    slots, source = forecast_slots(settings, place, day, day)
    zone = ZoneInfo(settings.timezone)
    lines = [f"{place.label} {day:%m/%d}（資料來源：{source}）"]
    for slot in slots:
        start = slot.start.astimezone(zone)
        if start.date() != day:
            continue
        summary = summarize_period([slot], slot.start, slot.end, source)
        if summary:
            lines.append(f"・{start:%H:%M}–{slot.end.astimezone(zone):%H:%M} {summary.describe()}")
    return "\n".join(lines)


def build_weather_tools(services: Services) -> list[BaseTool]:
    settings = services.settings

    @tool
    def get_weather(runtime: ToolRuntime[UserContext], location: str = "", day: str = "", days: int = 1) -> str:
        """Get the weather forecast in 3-hour blocks for a place, down to the district level in Taiwan (e.g. "信義區", "台中高鐵站", "Tokyo"). Leave location empty to use the user's saved home. day is YYYY-MM-DD (default today); days is how many days from that day, 1 to 7."""
        zone = ZoneInfo(settings.timezone)
        if location.strip():
            place = resolve_place(settings, location)
        else:
            place = load_user_places(services, runtime.context.user_id).home
        if place is None:
            return f"找不到地點「{location}」，請換個寫法，例如加上縣市或區名。" if location.strip() else "使用者還沒設定住家，請問他住哪一區。"
        try:
            first_day = date.fromisoformat(day) if day else datetime.now(zone).date()
        except ValueError:
            return "day 的格式要是 YYYY-MM-DD。"
        count = max(1, min(days, MAX_FORECAST_DAYS))
        try:
            return "\n\n".join(_day_report(settings, place, first_day + timedelta(days=offset)) for offset in range(count))
        except httpx.HTTPError:
            return "天氣服務暫時連不上，請稍後再試。"

    return [get_weather]
