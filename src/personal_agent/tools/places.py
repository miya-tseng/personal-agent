import logging
from dataclasses import asdict, dataclass, field
from functools import lru_cache

import httpx
from langchain.tools import ToolRuntime, tool
from langchain_core.tools import BaseTool

from personal_agent.config import Settings
from personal_agent.context import UserContext
from personal_agent.services import Services

logger = logging.getLogger(__name__)

GEOCODING_URL = "https://maps.googleapis.com/maps/api/geocode/json"
REQUEST_TIMEOUT_SECONDS = 10
TAIWAN = "TW"
HOME_PREFERENCE = "home_place"
WORK_PREFERENCE = "work_place"
WORK_DAYS_PREFERENCE = "work_days"
REMOTE_DAYS_PREFERENCE = "remote_days"
LEGACY_HOME_CITY_PREFERENCE = "home_city"
DEFAULT_WORK_DAYS = (1, 2, 3, 4, 5)
WEEKDAY_LABELS = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "日"}
VIRTUAL_LOCATION_MARKERS = ("://", "meet.google", "zoom.us", "teams.microsoft", "線上", "視訊")


@dataclass(frozen=True)
class Place:
    label: str
    latitude: float
    longitude: float
    country_code: str
    county: str = ""
    district: str = ""

    @property
    def in_taiwan(self) -> bool:
        return self.country_code == TAIWAN


@dataclass(frozen=True)
class UserPlaces:
    home: Place | None
    work: Place | None
    work_days: tuple[int, ...] = DEFAULT_WORK_DAYS
    remote_days: tuple[int, ...] = field(default_factory=tuple)

    def commutes_on(self, iso_weekday: int) -> bool:
        return self.work is not None and iso_weekday in self.work_days and iso_weekday not in self.remote_days


def normalize_taiwan_name(name: str) -> str:
    return name.replace("台", "臺")


def _components(result: dict) -> dict[str, dict]:
    return {kind: component for component in result["address_components"] for kind in component["types"]}


def _place_from_geocode(result: dict) -> Place:
    components = _components(result)
    country = components.get("country", {}).get("short_name", "")
    location = result["geometry"]["location"]
    county = district = ""
    if country == TAIWAN:
        county = normalize_taiwan_name(components.get("administrative_area_level_1", {}).get("long_name", ""))
        district = normalize_taiwan_name(components.get("administrative_area_level_2", {}).get("long_name", ""))
        label = f"{county}{district}" or result["formatted_address"]
    else:
        city = components.get("locality") or components.get("administrative_area_level_1") or {}
        label = city.get("long_name") or result["formatted_address"]
    return Place(
        label=label,
        latitude=location["lat"],
        longitude=location["lng"],
        country_code=country,
        county=county,
        district=district,
    )


def is_virtual_location(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in VIRTUAL_LOCATION_MARKERS)


@lru_cache(maxsize=512)
def _geocode(api_key: str, text: str) -> Place | None:
    params = {"address": text, "key": api_key, "language": "zh-TW", "region": "tw"}
    response = httpx.get(GEOCODING_URL, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    payload = response.json()
    if payload.get("status") != "OK" or not payload.get("results"):
        return None
    return _place_from_geocode(payload["results"][0])


def resolve_place(settings: Settings, text: str) -> Place | None:
    query = text.strip()
    if not query or is_virtual_location(query) or not settings.google_maps_api_key:
        return None
    try:
        return _geocode(settings.google_maps_api_key, query)
    except httpx.HTTPError as error:
        logger.warning("Geocoding failed for a place: %r", error)
        return None


def _stored_place(value: object) -> Place | None:
    if not isinstance(value, dict):
        return None
    try:
        return Place(**value)
    except TypeError:
        return None


def _weekdays(value: object, default: tuple[int, ...]) -> tuple[int, ...]:
    if not isinstance(value, list):
        return default
    return tuple(sorted({int(day) for day in value if 1 <= int(day) <= 7}))


def load_user_places(services: Services, user_id: str) -> UserPlaces:
    preferences = services.storage.preferences.get(user_id)
    home = _stored_place(preferences.get(HOME_PREFERENCE))
    if home is None:
        legacy = preferences.get(LEGACY_HOME_CITY_PREFERENCE) or services.settings.default_city
        home = resolve_place(services.settings, legacy)
    return UserPlaces(
        home=home,
        work=_stored_place(preferences.get(WORK_PREFERENCE)),
        work_days=_weekdays(preferences.get(WORK_DAYS_PREFERENCE), DEFAULT_WORK_DAYS),
        remote_days=_weekdays(preferences.get(REMOTE_DAYS_PREFERENCE), ()),
    )


def _weekday_text(days: tuple[int, ...]) -> str:
    return "、".join(f"週{WEEKDAY_LABELS[day]}" for day in days) or "無"


def describe_user_places(places: UserPlaces) -> str:
    lines = [
        f"・住家：{places.home.label if places.home else '還沒設定'}",
        f"・公司：{places.work.label if places.work else '還沒設定'}",
        f"・上班日：{_weekday_text(places.work_days)}",
        f"・在家工作：{_weekday_text(places.remote_days)}",
    ]
    return "\n".join(lines)


def build_place_tools(services: Services) -> list[BaseTool]:
    settings = services.settings
    preferences = services.storage.preferences

    def save_place(user_id: str, preference: str, text: str, role: str) -> str:
        place = resolve_place(settings, text)
        if place is None:
            return f"找不到「{text}」這個地點，請換個說法，例如「新北市中和區」。"
        preferences.update(user_id, {preference: asdict(place)})
        return f"好，{role}設定為 {place.label}。"

    @tool
    def set_home_place(place: str, runtime: ToolRuntime[UserContext]) -> str:
        """Save where the user lives, e.g. "中和" or "新北市中和區". Used for weather questions without a place and for the morning briefing."""
        return save_place(runtime.context.user_id, HOME_PREFERENCE, place, "住家")

    @tool
    def set_work_place(place: str, runtime: ToolRuntime[UserContext]) -> str:
        """Save where the user works, e.g. "信義區" or a company address. The morning briefing reports its weather during working hours on work days."""
        return save_place(runtime.context.user_id, WORK_PREFERENCE, place, "公司")

    @tool
    def set_work_days(runtime: ToolRuntime[UserContext], work_days: list[int] | None = None, remote_days: list[int] | None = None) -> str:
        """Save which weekdays the user goes to work and which they work from home. Days are ISO weekdays: 1 = Monday ... 7 = Sunday. Omit a list to keep its current value."""
        values: dict[str, list[int]] = {}
        if work_days is not None:
            values[WORK_DAYS_PREFERENCE] = sorted({day for day in work_days if 1 <= day <= 7})
        if remote_days is not None:
            values[REMOTE_DAYS_PREFERENCE] = sorted({day for day in remote_days if 1 <= day <= 7})
        if not values:
            return "沒有要修改的內容。"
        preferences.update(runtime.context.user_id, values)
        changes = []
        if WORK_DAYS_PREFERENCE in values:
            changes.append(f"・上班日：{_weekday_text(tuple(values[WORK_DAYS_PREFERENCE]))}")
        if REMOTE_DAYS_PREFERENCE in values:
            changes.append(f"・在家工作：{_weekday_text(tuple(values[REMOTE_DAYS_PREFERENCE]))}")
        return "已更新：\n" + "\n".join(changes)

    @tool
    def get_my_places(runtime: ToolRuntime[UserContext]) -> str:
        """Show the user's saved home, work place and work days."""
        return describe_user_places(load_user_places(services, runtime.context.user_id))

    return [set_home_place, set_work_place, set_work_days, get_my_places]
