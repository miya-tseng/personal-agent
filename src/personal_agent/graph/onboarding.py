import re
from dataclasses import asdict, dataclass

from personal_agent.accounts.service import AccountLinkError
from personal_agent.services import Services
from personal_agent.tools.accounts import DAILY_BRIEFING_PREFERENCE
from personal_agent.tools.places import (
    HOME_PREFERENCE,
    REMOTE_DAYS_PREFERENCE,
    WEEKDAY_LABELS,
    WORK_DAYS_PREFERENCE,
    WORK_PREFERENCE,
    describe_user_places,
    load_user_places,
    resolve_place,
)

ONBOARDING_PREFERENCE = "onboarding_step"
REDO_PREFERENCE = "onboarding_redo"
GOOGLE_CONNECTOR = "google"
STEP_GOOGLE = "google"
STEP_HOME = "home"
STEP_WORK = "work"
STEP_WORK_DAYS = "work_days"
STEP_BRIEFING = "briefing"
STEP_DONE = "done"
STEPS = (STEP_GOOGLE, STEP_HOME, STEP_WORK, STEP_WORK_DAYS, STEP_BRIEFING)

SKIP = "跳過"
LATER = "之後再說"
CONNECTED = "已經連好了"
STOP = "先不要設定"
NO_FIXED_WORKPLACE = "沒有固定上班地點"
WEEKDAYS_ONLY = "週一到週五"
MON_TO_THU = "週一到週四"
NOT_FIXED = "不固定"
YES = "好"
NO = "不用"

SKIP_WORDS = {SKIP, LATER, "略過", "下一題", "下一步", "不知道"}
STOP_WORDS = {STOP, "不要設定", "結束設定", "停止設定"}
RESTART_COMMANDS = {"重新設定", "/setup"}
YES_WORDS = {YES, "好的", "好啊", "要", "可以", "ok", "OK", "開", "開啟"}
NO_WORKPLACE_WORDS = {NO_FIXED_WORKPLACE, "在家工作", "沒有上班", "沒上班", "不用上班", "退休", "學生"}
WEEKDAY_NUMBERS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7}
WEEKDAY_ALIASES = (("每天", "一到日"), ("天天", "一到日"), ("星期天", "週日"), ("禮拜天", "週日"), ("週天", "週日"), ("周天", "週日"), ("週末", "六日"), ("周末", "六日"), ("平日", "一到五"))
WEEKDAY_RANGE = re.compile(r"[週周星期禮拜]*([一二三四五六日])\s*[到至\-~－]\s*[週周星期禮拜]*([一二三四五六日])")
WEEKDAY_SINGLE = re.compile(r"[一二三四五六日]")
REMOTE_DAYS = re.compile(r"((?:[週周星期禮拜]*[一二三四五六日][、和及]?)+)在家")
OFF_DAYS = re.compile(r"((?:[週周星期禮拜]*[一二三四五六日][、和及]?)+)(?:休息|放假|休假|不用上班|沒上班)")

WELCOME = "嗨！我是 Buddy，你的 LINE 私人助理 👋\n我可以幫你看行程、排行程、記帳、查天氣，每天早上也能整理今天的重點給你。\n\n先花一分鐘認識你，一題一題來，隨時可以按「跳過」。"
REDO_PREFACE = "好，我們重新設定一次，一題一題來，隨時可以按「跳過」。"
DONE_TEXT = "設定完成 🎉 目前記住的是：\n{summary}\n\n之後想改，直接跟我說就好，例如「我搬到板橋了」「週三在家工作」。說「說明」可以看我會做什麼。"
STOPPED_TEXT = "好，先不設定。之後想設定，跟我說「重新設定」就好。"


@dataclass(frozen=True)
class OnboardingPrompt:
    text: str
    suggestions: tuple[str, ...] = ()


def _normalize_weekdays(text: str) -> str:
    for alias, replacement in WEEKDAY_ALIASES:
        text = text.replace(alias, replacement)
    return text


def _parse_weekdays(text: str) -> list[int]:
    days: set[int] = set()
    for start, end in WEEKDAY_RANGE.findall(text):
        first, last = WEEKDAY_NUMBERS[start], WEEKDAY_NUMBERS[end]
        days.update(range(first, last + 1) if first <= last else [*range(first, 8), *range(1, last + 1)])
    remaining = WEEKDAY_RANGE.sub("", text)
    days.update(WEEKDAY_NUMBERS[character] for character in WEEKDAY_SINGLE.findall(remaining))
    return sorted(days)


def parse_work_schedule(text: str) -> tuple[list[int], list[int]]:
    remaining = _normalize_weekdays(text)
    remote_days: list[int] = []
    off_days: set[int] = set()
    for match in reversed(list(REMOTE_DAYS.finditer(remaining))):
        remote_days.extend(_parse_weekdays(match.group(1)))
        remaining = remaining[: match.start()] + remaining[match.end() :]
    for match in reversed(list(OFF_DAYS.finditer(remaining))):
        off_days.update(_parse_weekdays(match.group(1)))
        remaining = remaining[: match.start()] + remaining[match.end() :]
    work_days = [day for day in _parse_weekdays(remaining) if day not in off_days]
    return work_days, sorted(set(remote_days))


def _weekday_text(days: list[int]) -> str:
    return "、".join(f"週{WEEKDAY_LABELS[day]}" for day in days)


class Onboarding:
    def __init__(self, services: Services):
        self._services = services
        self._preferences = services.storage.preferences

    def current_step(self, user_id: str) -> str | None:
        return self._preferences.get(user_id).get(ONBOARDING_PREFERENCE)

    def is_active(self, user_id: str) -> bool:
        step = self.current_step(user_id)
        return step is not None and step != STEP_DONE

    def has_started(self, user_id: str) -> bool:
        return self.current_step(user_id) is not None

    def start(self, user_id: str, preface: str = WELCOME, redo: bool = False) -> OnboardingPrompt:
        self._preferences.update(user_id, {REDO_PREFERENCE: redo})
        prompt = self._advance(user_id, after=None)
        return OnboardingPrompt(f"{preface}\n\n{prompt.text}", prompt.suggestions)

    def answer(self, user_id: str, text: str) -> OnboardingPrompt:
        step = self.current_step(user_id)
        reply = text.strip()
        if reply in STOP_WORDS:
            self._set_step(user_id, STEP_DONE)
            return OnboardingPrompt(STOPPED_TEXT)
        handler = {
            STEP_GOOGLE: self._answer_google,
            STEP_HOME: self._answer_home,
            STEP_WORK: self._answer_work,
            STEP_WORK_DAYS: self._answer_work_days,
            STEP_BRIEFING: self._answer_briefing,
        }.get(step or "")
        if handler is None:
            return self.start(user_id)
        acknowledgement, retry = handler(user_id, reply)
        if retry is not None:
            return retry
        next_prompt = self._advance(user_id, after=step)
        text_parts = [part for part in (acknowledgement, next_prompt.text) if part]
        return OnboardingPrompt("\n\n".join(text_parts), next_prompt.suggestions)

    def _set_step(self, user_id: str, step: str) -> None:
        self._preferences.update(user_id, {ONBOARDING_PREFERENCE: step})

    def _advance(self, user_id: str, after: str | None) -> OnboardingPrompt:
        start = 0 if after is None else STEPS.index(after) + 1
        for step in STEPS[start:]:
            prompt = self._question(user_id, step)
            if prompt is not None:
                self._set_step(user_id, step)
                return prompt
        self._preferences.update(user_id, {ONBOARDING_PREFERENCE: STEP_DONE, REDO_PREFERENCE: False})
        places = load_user_places(self._services, user_id)
        return OnboardingPrompt(DONE_TEXT.format(summary=describe_user_places(places)))

    def _google_connected(self, user_id: str) -> bool:
        return any(connection.connector_id == GOOGLE_CONNECTOR for connection in self._services.accounts.connected_accounts(user_id))

    def _question(self, user_id: str, step: str) -> OnboardingPrompt | None:
        preferences = self._preferences.get(user_id)
        redo = bool(preferences.get(REDO_PREFERENCE))
        if step == STEP_GOOGLE:
            if self._google_connected(user_id):
                return None
            try:
                link = self._services.accounts.create_link(user_id, GOOGLE_CONNECTOR)
            except AccountLinkError:
                return None
            return OnboardingPrompt(
                "① 先連結你的 Google 帳號，我才能幫你看行程、排行程、查信。\n"
                f"點這個連結 → 登入 Google → 按「允許」（10 分鐘內有效）：\n{link}\n\n"
                "連好之後按「已經連好了」。",
                (CONNECTED, LATER),
            )
        if step == STEP_HOME:
            if preferences.get(HOME_PREFERENCE) and not redo:
                return None
            return OnboardingPrompt(
                "② 你住哪一區？\n因為每天早上要幫你看出門前和晚上回家的天氣，需要知道是哪一區，台灣可以精準到區。\n"
                "例如「中和」「台中西屯區」。",
                (SKIP,),
            )
        if step == STEP_WORK:
            if preferences.get(WORK_PREFERENCE) and not redo:
                return None
            return OnboardingPrompt(
                "③ 你在哪一區上班或上課？\n白天的天氣我會看那邊，下雨的話早上就先提醒你帶傘。\n例如「信義區」「內湖科學園區」。",
                (NO_FIXED_WORKPLACE, SKIP),
            )
        if step == STEP_WORK_DAYS:
            if not preferences.get(WORK_PREFERENCE) or (WORK_DAYS_PREFERENCE in preferences and not redo):
                return None
            return OnboardingPrompt(
                "④ 平常哪幾天會去那邊？有固定在家工作的日子也可以一起說，例如「週一到週五，週三在家」。",
                (WEEKDAYS_ONLY, MON_TO_THU, NOT_FIXED),
            )
        if step == STEP_BRIEFING:
            if DAILY_BRIEFING_PREFERENCE in preferences and not redo:
                return None
            return OnboardingPrompt(
                "⑤ 要不要每天早上 8 點收到早安摘要？\n我會整理今天的行程、到期的待辦，還有住家、上班地點和行程地點的天氣。",
                (YES, NO),
            )
        return None

    def _answer_google(self, user_id: str, reply: str) -> tuple[str, OnboardingPrompt | None]:
        if self._google_connected(user_id):
            return "✅ Google 已經連好了。", None
        if reply == CONNECTED:
            return "我這邊還沒看到連結完成，可能還在處理中。之後想連，跟我說「連結 Google」就好。", None
        return "好，之後想連，跟我說「連結 Google」就好。", None

    def _save_place(self, user_id: str, preference: str, reply: str, role: str, retry: OnboardingPrompt) -> tuple[str, OnboardingPrompt | None]:
        place = resolve_place(self._services.settings, reply)
        if place is None:
            return "", OnboardingPrompt(f"我找不到「{reply}」這個地點，可以再說一次是哪一區嗎？", retry.suggestions)
        self._preferences.update(user_id, {preference: asdict(place)})
        return f"記下了，{role}：{place.label}（不對的話直接再說一次）。", None

    def _answer_home(self, user_id: str, reply: str) -> tuple[str, OnboardingPrompt | None]:
        if reply in SKIP_WORDS:
            return "好，先跳過。沒設定的話，天氣會先看台北。", None
        return self._save_place(user_id, HOME_PREFERENCE, reply, "住家", OnboardingPrompt("", (SKIP,)))

    def _answer_work(self, user_id: str, reply: str) -> tuple[str, OnboardingPrompt | None]:
        if reply in SKIP_WORDS or reply in NO_WORKPLACE_WORDS:
            return "好，白天就看住家附近的天氣。", None
        return self._save_place(user_id, WORK_PREFERENCE, reply, "上班地點", OnboardingPrompt("", (NO_FIXED_WORKPLACE, SKIP)))

    def _answer_work_days(self, user_id: str, reply: str) -> tuple[str, OnboardingPrompt | None]:
        if reply in SKIP_WORDS or reply == NOT_FIXED:
            return "好，先當作週一到週五，之後可以再跟我說。", None
        work_days, remote_days = parse_work_schedule(reply)
        if not work_days:
            return "", OnboardingPrompt("我沒看懂是哪幾天，可以像「週一到週五」這樣說嗎？", (WEEKDAYS_ONLY, MON_TO_THU, NOT_FIXED))
        values: dict[str, list[int]] = {WORK_DAYS_PREFERENCE: work_days, REMOTE_DAYS_PREFERENCE: remote_days}
        self._preferences.update(user_id, values)
        office_days = [day for day in work_days if day not in remote_days]
        note = f"記下了：{_weekday_text(office_days)}去公司" if office_days else "記下了：都在家工作"
        if remote_days and office_days:
            note += f"，{_weekday_text(remote_days)}在家工作"
        return note + "。", None

    def _answer_briefing(self, user_id: str, reply: str) -> tuple[str, OnboardingPrompt | None]:
        enabled = reply in YES_WORDS
        self._preferences.update(user_id, {DAILY_BRIEFING_PREFERENCE: enabled})
        return ("好，明天早上 8 點見 ☀️" if enabled else "好，不會主動傳早安摘要給你。"), None
