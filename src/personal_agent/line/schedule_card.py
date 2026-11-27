from collections import OrderedDict
from datetime import date

from linebot.v3.messaging import FlexContainer, FlexMessage

WEEKDAY_NAMES = ["一", "二", "三", "四", "五", "六", "日"]
MAX_EVENTS = 20
CARD_BACKGROUND = "#FFFFFF"
HEADER_BACKGROUND = "#F8F4EE"
TITLE_COLOR = "#2B2A28"
MUTED_COLOR = "#8A8578"
DATE_COLOR = "#5868D2"
SEPARATOR_COLOR = "#EFEAE1"
EMPTY_MESSAGE = "這段時間沒有行程，好好休息 ☕"


def _date_label(iso_date: str) -> str:
    day = date.fromisoformat(iso_date)
    return f"{day.month}/{day.day}（{WEEKDAY_NAMES[day.weekday()]}）"


def _range_title(start_date: str, end_date: str) -> str:
    if start_date == end_date:
        return _date_label(start_date)
    return f"{_date_label(start_date)} – {_date_label(end_date)}"


def _merge(artifacts: list[dict]) -> tuple[str, str, list[dict]]:
    start_date: str = min(str(artifact["start_date"]) for artifact in artifacts)
    end_date: str = max(str(artifact["end_date"]) for artifact in artifacts)
    unique: OrderedDict[tuple[str, str], dict] = OrderedDict()
    for artifact in artifacts:
        for event in artifact["events"]:
            unique.setdefault((event["event_id"], event["start_date"]), event)
    events = sorted(unique.values(), key=lambda item: (item["start_date"], item["all_day"] is False, item["start_time"]))
    return start_date, end_date, events


def _time_column(event: dict) -> dict:
    if event["all_day"]:
        lines = [{"type": "text", "text": "整天", "size": "sm", "weight": "bold", "color": TITLE_COLOR}]
    else:
        end_label = event["end_time"] if event["end_date"] == event["start_date"] else f"隔天 {event['end_time']}"
        lines = [
            {"type": "text", "text": event["start_time"], "size": "sm", "weight": "bold", "color": TITLE_COLOR},
            {"type": "text", "text": end_label, "size": "xs", "color": MUTED_COLOR},
        ]
    return {"type": "box", "layout": "vertical", "width": "62px", "contents": lines}


def _event_row(event: dict) -> dict:
    details = [{"type": "text", "text": event["title"], "size": "md", "weight": "bold", "color": TITLE_COLOR, "wrap": True}]
    if event["location"]:
        details.append({"type": "text", "text": f"📍 {event['location']}", "size": "xs", "color": MUTED_COLOR, "wrap": True})
    return {
        "type": "box",
        "layout": "horizontal",
        "spacing": "md",
        "contents": [
            _time_column(event),
            {"type": "box", "layout": "vertical", "width": "4px", "cornerRadius": "2px", "backgroundColor": event["color"], "contents": []},
            {"type": "box", "layout": "vertical", "flex": 1, "spacing": "xs", "contents": details},
        ],
    }


def _body(events: list[dict]) -> list[dict]:
    if not events:
        return [{"type": "text", "text": EMPTY_MESSAGE, "size": "sm", "color": MUTED_COLOR, "wrap": True, "align": "center"}]
    grouped: OrderedDict[str, list[dict]] = OrderedDict()
    for event in events[:MAX_EVENTS]:
        grouped.setdefault(event["start_date"], []).append(event)
    sections: list[dict] = []
    for index, (day, day_events) in enumerate(grouped.items()):
        if index:
            sections.append({"type": "separator", "color": SEPARATOR_COLOR, "margin": "lg"})
        sections.append(
            {"type": "text", "text": _date_label(day), "size": "sm", "weight": "bold", "color": DATE_COLOR, "margin": "lg" if index else "none"}
        )
        sections.extend({**_event_row(event), "margin": "md"} for event in day_events)
    if len(events) > MAX_EVENTS:
        sections.append({"type": "text", "text": f"還有 {len(events) - MAX_EVENTS} 個行程…", "size": "xs", "color": MUTED_COLOR, "margin": "lg"})
    return sections


def _alt_text(title: str, events: list[dict]) -> str:
    if not events:
        return f"{title}沒有行程"
    first = events[0]
    when = "整天" if first["all_day"] else first["start_time"]
    return f"{title}：{len(events)} 個行程，最近是 {when} {first['title']}"[:400]


def build_schedule_card(artifacts: list[dict]) -> FlexMessage | None:
    artifacts = [artifact for artifact in artifacts if artifact]
    if not artifacts:
        return None
    start_date, end_date, events = _merge(artifacts)
    title = _range_title(start_date, end_date)
    subtitle = f"{len(events)} 個行程" if events else "沒有行程"
    bubble = {
        "type": "bubble",
        "size": "mega",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": HEADER_BACKGROUND,
            "paddingAll": "16px",
            "contents": [
                {"type": "text", "text": "📅 行程", "size": "xs", "color": MUTED_COLOR},
                {"type": "text", "text": title, "size": "lg", "weight": "bold", "color": TITLE_COLOR, "wrap": True, "margin": "xs"},
                {"type": "text", "text": subtitle, "size": "xs", "color": MUTED_COLOR, "margin": "xs"},
            ],
        },
        "body": {"type": "box", "layout": "vertical", "paddingAll": "16px", "backgroundColor": CARD_BACKGROUND, "contents": _body(events)},
    }
    return FlexMessage(altText=_alt_text(title, events), contents=FlexContainer.from_dict(bubble))
