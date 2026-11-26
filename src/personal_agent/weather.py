import httpx
from langchain_core.tools import BaseTool, tool

from personal_agent.config import Settings

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
REQUEST_TIMEOUT_SECONDS = 10
MAX_FORECAST_DAYS = 7
WEATHER_CODE_LABELS = {
    0: "晴",
    1: "大致晴朗",
    2: "多雲",
    3: "陰",
    45: "霧",
    48: "霧",
    51: "毛毛雨",
    53: "毛毛雨",
    55: "毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "凍雨",
    67: "凍雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    80: "陣雨",
    81: "陣雨",
    82: "強陣雨",
    95: "雷雨",
    96: "雷雨伴冰雹",
    99: "雷雨伴冰雹",
}


def _find_location(client: httpx.Client, location: str) -> dict | None:
    response = client.get(GEOCODING_URL, params={"name": location, "count": 1, "language": "zh"})
    response.raise_for_status()
    results = response.json().get("results") or []
    return results[0] if results else None


def build_weather_tools(settings: Settings) -> list[BaseTool]:
    @tool
    def get_weather(location: str, days: int = 3) -> str:
        """Get the current weather and daily forecast for a city or place name (e.g. "台北", "Tokyo"). days is 1 to 7."""
        days = max(1, min(days, MAX_FORECAST_DAYS))
        try:
            with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS) as client:
                place = _find_location(client, location)
                if place is None:
                    return f"找不到地點「{location}」，請換個寫法，例如英文城市名。"
                response = client.get(
                    FORECAST_URL,
                    params={
                        "latitude": place["latitude"],
                        "longitude": place["longitude"],
                        "timezone": settings.timezone,
                        "forecast_days": days,
                        "current": "temperature_2m,apparent_temperature,weather_code",
                        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                    },
                )
                response.raise_for_status()
                forecast = response.json()
        except httpx.HTTPError:
            return "天氣服務暫時連不上，請稍後再試。"

        current = forecast["current"]
        daily = forecast["daily"]
        place_name = ", ".join(part for part in (place.get("name"), place.get("admin1"), place.get("country")) if part)
        lines = [
            f"{place_name} 現在 {current['temperature_2m']}°C（體感 {current['apparent_temperature']}°C），"
            f"{WEATHER_CODE_LABELS.get(current['weather_code'], '未知')}"
        ]
        for index, day in enumerate(daily["time"]):
            lines.append(
                f"{day}：{WEATHER_CODE_LABELS.get(daily['weather_code'][index], '未知')}，"
                f"{daily['temperature_2m_min'][index]}–{daily['temperature_2m_max'][index]}°C，"
                f"降雨機率 {daily['precipitation_probability_max'][index]}%"
            )
        return "\n".join(lines)

    return [get_weather]
