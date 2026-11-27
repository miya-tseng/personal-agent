import re
from datetime import date, timedelta

TODAY_SCHEDULE_TEXT = "今天有什麼行程？"
WEEK_SCHEDULE_TEXT = "這週有什麼行程？"
PICKED_DATE_QUESTION = "{date} 有什麼行程？"
PICKED_DATE_PATTERN = re.compile(r"(\d{4}-\d{2}-\d{2}) 有什麼行程？")


def picked_date_question(day: date) -> str:
    return PICKED_DATE_QUESTION.format(date=day.isoformat())


def schedule_shortcut_range(text: str, today: date) -> tuple[date, date] | None:
    if text == TODAY_SCHEDULE_TEXT:
        return today, today
    if text == WEEK_SCHEDULE_TEXT:
        return today, today + timedelta(days=6 - today.weekday())
    match = PICKED_DATE_PATTERN.fullmatch(text)
    if match is None:
        return None
    picked = date.fromisoformat(match.group(1))
    return picked, picked
