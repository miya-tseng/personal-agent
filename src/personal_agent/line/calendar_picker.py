import calendar
from datetime import date

from linebot.v3.messaging import FlexContainer, FlexMessage

MONTH_DATA_PREFIX = "calendar-month:"
DAY_DATA_PREFIX = "pick-date:"
CURRENT_MONTH = "current"
WEEKDAY_HEADERS = ("日", "一", "二", "三", "四", "五", "六")
HEADER_BACKGROUND = "#F8F4EE"
TITLE_COLOR = "#2B2A28"
DAY_COLOR = "#2B2A28"
WEEKEND_COLOR = "#C9584E"
MUTED_COLOR = "#B5AFA4"
TODAY_BACKGROUND = "#5868D2"
TODAY_COLOR = "#FFFFFF"
EVENT_DOT_COLOR = "#D08A2E"
NAV_COLOR = "#5868D2"


def month_data(year: int, month: int) -> str:
    return f"{MONTH_DATA_PREFIX}{year:04d}-{month:02d}"


def day_data(day: date) -> str:
    return f"{DAY_DATA_PREFIX}{day.isoformat()}"


def parse_month_data(data: str, today: date) -> tuple[int, int] | None:
    if not data.startswith(MONTH_DATA_PREFIX):
        return None
    value = data.removeprefix(MONTH_DATA_PREFIX)
    if value == CURRENT_MONTH:
        return today.year, today.month
    try:
        year, month = (int(part) for part in value.split("-"))
    except ValueError:
        return None
    return (year, month) if 1 <= month <= 12 else None


def parse_day_data(data: str) -> date | None:
    if not data.startswith(DAY_DATA_PREFIX):
        return None
    try:
        return date.fromisoformat(data.removeprefix(DAY_DATA_PREFIX))
    except ValueError:
        return None


def month_range(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def _shift_month(year: int, month: int, offset: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + offset
    return index // 12, index % 12 + 1


def _nav_button(label: str, year: int, month: int) -> dict:
    return {
        "type": "box",
        "layout": "vertical",
        "width": "44px",
        "height": "36px",
        "justifyContent": "center",
        "action": {"type": "postback", "label": label, "data": month_data(year, month)},
        "contents": [{"type": "text", "text": label, "size": "xl", "color": NAV_COLOR, "align": "center", "weight": "bold"}],
    }


def _day_cell(day: date | None, today: date, event_days: set[date]) -> dict:
    if day is None:
        return {"type": "box", "layout": "vertical", "flex": 1, "height": "44px", "contents": []}
    is_today = day == today
    is_weekend = day.weekday() >= 5
    if is_today:
        color = TODAY_COLOR
    elif day < today:
        color = MUTED_COLOR
    else:
        color = WEEKEND_COLOR if is_weekend else DAY_COLOR
    number = {
        "type": "box",
        "layout": "vertical",
        "width": "30px",
        "height": "30px",
        "cornerRadius": "15px",
        "justifyContent": "center",
        "backgroundColor": TODAY_BACKGROUND if is_today else "#FFFFFF00",
        "contents": [{"type": "text", "text": str(day.day), "size": "sm", "align": "center", "color": color, "weight": "bold" if is_today else "regular"}],
    }
    dot = {
        "type": "box",
        "layout": "vertical",
        "width": "5px",
        "height": "5px",
        "cornerRadius": "3px",
        "backgroundColor": EVENT_DOT_COLOR if day in event_days else "#FFFFFF00",
        "contents": [],
    }
    return {
        "type": "box",
        "layout": "vertical",
        "flex": 1,
        "height": "44px",
        "alignItems": "center",
        "spacing": "xs",
        "action": {"type": "postback", "label": f"{day.month}/{day.day}", "data": day_data(day)},
        "contents": [number, dot],
    }


def build_month_picker(year: int, month: int, today: date, event_days: set[date]) -> FlexMessage:
    previous_year, previous_month = _shift_month(year, month, -1)
    next_year, next_month = _shift_month(year, month, 1)
    weeks = calendar.Calendar(firstweekday=calendar.SUNDAY).monthdatescalendar(year, month)
    week_rows = [
        {
            "type": "box",
            "layout": "horizontal",
            "contents": [_day_cell(day if day.month == month else None, today, event_days) for day in week],
        }
        for week in weeks
    ]
    weekday_row = {
        "type": "box",
        "layout": "horizontal",
        "margin": "sm",
        "contents": [
            {
                "type": "text",
                "text": name,
                "flex": 1,
                "size": "xs",
                "align": "center",
                "weight": "bold",
                "color": WEEKEND_COLOR if name in ("日", "六") else "#8A8578",
            }
            for name in WEEKDAY_HEADERS
        ],
    }
    bubble = {
        "type": "bubble",
        "size": "mega",
        "header": {
            "type": "box",
            "layout": "horizontal",
            "backgroundColor": HEADER_BACKGROUND,
            "paddingAll": "12px",
            "alignItems": "center",
            "contents": [
                _nav_button("‹", previous_year, previous_month),
                {"type": "text", "text": f"{year} 年 {month} 月", "flex": 1, "size": "lg", "weight": "bold", "align": "center", "color": TITLE_COLOR},
                _nav_button("›", next_year, next_month),
            ],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "paddingAll": "12px",
            "spacing": "xs",
            "contents": [
                weekday_row,
                {"type": "separator", "margin": "sm", "color": "#EFEAE1"},
                *week_rows,
                {"type": "text", "text": "點日期看當天行程・橘點表示有行程", "size": "xxs", "color": "#8A8578", "align": "center", "margin": "md"},
            ],
        },
    }
    return FlexMessage(altText=f"{year} 年 {month} 月月曆，點日期查看行程", contents=FlexContainer.from_dict(bubble))
